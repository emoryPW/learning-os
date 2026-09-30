"""Schemas and examples: committed files must match the models, and every example must really work.

Regenerate the generated example files with:  LEARNING_OS_REGEN_EXAMPLES=1 .venv/bin/python -m pytest tests/test_ai_examples.py
(the schema files are regenerated with scripts/gen_schemas.sh).
"""

from __future__ import annotations

import copy
import json
import os
import stat

import pytest
from jsonschema import Draft202012Validator
from test_ai_support import (
    EXAMPLES_DIR,
    NOW,
    REPO_ROOT,
    SCHEMAS_DIR,
    build_scenario,
    fingerprint,
    make_proposal,
)

from app import cli
from app.schemas.proposal import ContextDoc, Proposal, context_json_schema, proposal_json_schema
from app.security import Principal
from app.services import context_export, proposals
from app.services import plan as plan_service

REGEN = os.environ.get("LEARNING_OS_REGEN_EXAMPLES") == "1"

PROPOSAL_EXAMPLES = ("proposal.example.json", "proposal.stable-phase.example.json")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def proposal_validator() -> Draft202012Validator:
    schema = proposal_json_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.fixture
def scenario(conn, freeze):
    freeze(NOW)
    build_scenario(conn)
    return conn


# =========================================================================== schema files


def test_committed_schema_files_match_the_models():
    assert load(SCHEMAS_DIR / "proposal.schema.json") == proposal_json_schema(), "run scripts/gen_schemas.sh"
    assert load(SCHEMAS_DIR / "context.schema.json") == context_json_schema(), "run scripts/gen_schemas.sh"


def test_the_cli_writes_exactly_the_committed_files(tmp_path):
    assert cli.main(["schemas", "--out", str(tmp_path)]) == 0
    for name in ("proposal.schema.json", "context.schema.json"):
        assert (tmp_path / name).read_text(encoding="utf-8") == (SCHEMAS_DIR / name).read_text(
            encoding="utf-8"
        ), name


def test_gen_schemas_script_is_a_thin_executable_wrapper():
    script = REPO_ROOT / "scripts" / "gen_schemas.sh"
    assert script.is_file() and script.stat().st_mode & stat.S_IXUSR
    text = script.read_text(encoding="utf-8")
    assert "app.cli schemas" in text and len(text.splitlines()) < 30


def test_both_schemas_are_valid_json_schema():
    Draft202012Validator.check_schema(proposal_json_schema())
    Draft202012Validator.check_schema(context_json_schema())


# =========================================================================== proposal schema behaviour


@pytest.mark.parametrize("name", PROPOSAL_EXAMPLES)
def test_proposal_examples_satisfy_the_schema_and_the_model(name):
    data = load(EXAMPLES_DIR / name)
    errors = list(proposal_validator().iter_errors(data))
    assert not errors, [(list(e.path), e.message) for e in errors]
    Proposal.model_validate(data)


def test_the_main_example_uses_all_four_operation_types():
    ops = load(EXAMPLES_DIR / "proposal.example.json")["operations"]
    assert [op["op"] for op in ops] == ["update_block", "add_block", "cancel_block", "update_template"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(override=True),
        lambda d: d["operations"][0].update(override=True),
        lambda d: d["operations"][0]["changes"].update(protected=False),
        lambda d: d.pop("summary"),
        lambda d: d["operations"][0].pop("reason"),
        lambda d: d.update(operations=[]),
        lambda d: d.update(schema_version="2.0"),
        lambda d: d["operations"][1].update(category="yoga"),
        lambda d: d["operations"][1].update(start_time="9:00"),
        lambda d: d["operations"][2].update(block_id="wed_51046"),
        lambda d: d["operations"][3].pop("effective_from"),
        lambda d: d["operations"][3].update(op="drop_table"),
    ],
)
def test_the_schema_rejects_what_the_service_rejects(mutate):
    data = copy.deepcopy(load(EXAMPLES_DIR / "proposal.example.json"))
    mutate(data)
    assert not proposal_validator().is_valid(data)
    with pytest.raises(Exception):  # noqa: B017,PT011 - pydantic ValidationError
        Proposal.model_validate(data)


# =========================================================================== the examples really work


def test_the_main_example_is_valid_against_the_scenario_plan(scenario):
    data = load(EXAMPLES_DIR / "proposal.example.json")
    before = fingerprint(scenario)
    result = proposals.create(scenario, data, "cli", Principal("token"))
    assert result["validity"] == "valid", result["preview"]["errors"]
    assert result["preview"]["needs_ack"] == []
    totals = result["preview"]["totals"]
    assert (
        totals["blocks_added"],
        totals["blocks_updated"],
        totals["blocks_cancelled"],
        totals["template_sets_created"],
    ) == (1, 1, 1, 1)
    assert fingerprint(scenario) == before


def test_the_stable_phase_example_matches_what_the_app_generates(scenario):
    data = load(EXAMPLES_DIR / "proposal.stable-phase.example.json")
    assert data["operations"] == plan_service.stable_phase_ops(scenario, "2026-10-26")
    result = proposals.create(scenario, data, "cli", Principal("token"))
    assert result["validity"] == "valid", result["preview"]["errors"]
    applied = proposals.apply(scenario, data["proposal_id"], [], Principal("browser"))
    assert applied["applied_version"] == 2
    assert plan_service.planread.get_block(scenario, "b_20261026_mon_D")["title"] == "求职批处理"


def test_the_example_proposals_use_ids_from_the_example_context():
    ctx = load(EXAMPLES_DIR / "context.example.json")
    real = {b["id"] for day in ctx["upcoming_plan"]["days"] for b in day["blocks"] if b["proposal_editable"]}
    slots = {s["slot_key"] for s in ctx["template"]["slots"] if s["proposal_editable"]}
    example = load(EXAMPLES_DIR / "proposal.example.json")
    assert example["base_plan_version"] == ctx["plan_version"]
    assert example["allowed_range"] == ctx["allowed_range"]
    assert example["timezone"] == ctx["timezone"]
    for op in example["operations"]:
        if "block_id" in op:
            assert op["block_id"] in real, op["block_id"]
        for change in op.get("changes", []) if op["op"] == "update_template" else []:
            assert change["slot_key"] in slots


# =========================================================================== generated example files


def check_or_write(path, text: str) -> None:
    if REGEN:
        path.write_text(text, encoding="utf-8")
        return
    assert path.read_text(encoding="utf-8") == text, (
        f"{path.name} is stale: rerun with LEARNING_OS_REGEN_EXAMPLES=1"
    )


def test_context_example_files_are_what_the_code_produces(scenario):
    ctx = context_export.build_context(scenario, None, "token")
    md = context_export.render_markdown(ctx)
    check_or_write(
        EXAMPLES_DIR / "context.example.json", json.dumps(ctx, ensure_ascii=False, indent=2) + "\n"
    )
    check_or_write(EXAMPLES_DIR / "context.example.md", md if md.endswith("\n") else md + "\n")


def test_context_example_satisfies_its_schema_and_model():
    data = load(EXAMPLES_DIR / "context.example.json")
    errors = list(Draft202012Validator(context_json_schema()).iter_errors(data))
    assert not errors, [(list(e.path), e.message) for e in errors[:3]]
    ContextDoc.model_validate(data)
    assert data["options"]["include_notes"] is False and "note" not in json.dumps(data["upcoming_plan"])


def test_a_generated_proposal_skeleton_from_the_context_header_is_valid(scenario):
    ctx = context_export.build_context(scenario, None, "token")
    ops = [
        {
            "op": "add_block",
            "date": "2026-10-13",
            "start_time": "20:00",
            "end_time": "20:30",
            "title": "由上下文头部生成的提案",
            "category": "coding",
            "reason": "示例",
        }
    ]
    body = make_proposal(
        ctx["proposal_header"]["base_plan_version"],
        ops,
        allowed=(ctx["allowed_range"]["start_date"], ctx["allowed_range"]["end_date"]),
    )
    assert {k: body[k] for k in ("schema_version", "base_plan_version", "timezone", "allowed_range")} == ctx[
        "proposal_header"
    ]
    assert proposals.create(scenario, body, "api", Principal("token"))["validity"] == "valid"
