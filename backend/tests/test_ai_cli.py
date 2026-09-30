"""The command line: `python -m app.cli`, end to end against a real temp data directory."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import make_client
from jsonschema import Draft202012Validator
from plan_helpers import add_op, init_default_plan, update_op
from test_ai_support import (
    NOW,
    RANGE_END,
    TOMORROW,
    bid,
    build_scenario,
    fingerprint,
    make_proposal,
    proposal_count,
)

from app import cli, security, timeutil
from app.config import Config
from app.db import connect, migrate
from app.main import create_app
from app.schemas.proposal import context_json_schema
from app.services import plan as plan_service
from app.services import planread

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("LEARNING_OS_DATA_DIR", "LEARNING_OS_DEMO", "LEARNING_OS_PORT", "LEARNING_OS_DEV"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_preview_port_probe(monkeypatch):
    """submit-proposal probes the preview port (a credential-free GET) to warn about a foreign listener. These tests
    use the documented default port 8765, where a developer's own instance may really be running, so the probe is
    answered "nothing listens". The probe itself is tested against real listeners in test_cli_login_verify.py."""
    monkeypatch.setattr(cli, "probe_health", lambda *a, **k: cli.ProbeResult("refused"))


@pytest.fixture
def scenario(app, conn, freeze, cfg):
    freeze(NOW)
    build_scenario(conn)
    return conn


def run(cfg, *args):
    return cli.main(["--data-dir", str(cfg.data_dir), *[str(a) for a in args]])


def write(tmp_path, body, name="proposal.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return path


def good_proposal(**kw):
    return make_proposal(
        1, [add_op("2026-10-13", "20:00", "20:30", "CLI 提交的加练", "coding", "补练习")], **kw
    )


# =========================================================================== export-context


def test_export_context_writes_json_and_markdown(scenario, cfg, tmp_path, capsys):
    out = tmp_path / "share" / "ctx"
    assert run(cfg, "export-context", "--out", out) == 0
    text = capsys.readouterr()
    assert (out / "context.json").is_file() and (out / "context.md").is_file()
    ctx = json.loads((out / "context.json").read_text(encoding="utf-8"))
    assert Draft202012Validator(context_json_schema()).is_valid(ctx)
    assert ctx["plan_version"] == 1 and ctx["today"] == "2026-10-12"
    assert ctx["allowed_range"] == {"start_date": TOMORROW, "end_date": RANGE_END}
    md = (out / "context.md").read_text(encoding="utf-8")
    assert "b_20261013_tue_A" in md and md.endswith("\n")
    assert "计划版本 1" in text.out and str((out / "context.json").resolve()) in text.out
    assert "备注未包含" in text.out and "链接未包含" in text.out and "复盘未包含" in text.out
    assert text.err == ""
    token = security.read_token(cfg)
    assert token and token not in text.out + text.err + md + json.dumps(ctx)


def test_export_options_and_private_flags(scenario, cfg, tmp_path, capsys):
    plan_service.set_annotations(
        scenario,
        bid("2026-10-16", "fri-C"),
        note="命令行备注-XYZ",
        output_link="https://example.com/cli-link",
    )
    default_out, private_out = tmp_path / "a", tmp_path / "b"
    assert run(cfg, "export-context", "--out", default_out) == 0
    assert (
        run(
            cfg,
            "export-context",
            "--out",
            private_out,
            "--days-forward",
            "5",
            "--days-back",
            "3",
            "--include-notes",
            "--include-links",
        )
        == 0
    )
    plain = (default_out / "context.json").read_text(encoding="utf-8") + (
        default_out / "context.md"
    ).read_text(encoding="utf-8")
    assert "命令行备注-XYZ" not in plain and "cli-link" not in plain
    private = json.loads((private_out / "context.json").read_text(encoding="utf-8"))
    assert private["options"] == {
        "days_back": 3,
        "days_forward": 5,
        "include_notes": True,
        "include_links": True,
        "include_reviews": False,
    }
    assert len(private["upcoming_plan"]["days"]) == 5 and len(private["recent_execution"]["days"]) == 3
    assert "命令行备注-XYZ" not in json.dumps(private), "friday is outside the 5-day window"
    assert run(cfg, "export-context", "--out", tmp_path / "c", "--include-notes", "--include-links") == 0
    full = (tmp_path / "c" / "context.json").read_text(encoding="utf-8")
    assert "命令行备注-XYZ" in full and "https://example.com/cli-link" in full
    assert "备注已包含" in capsys.readouterr().out


def test_export_failures_have_clear_exit_codes(conn, freeze, cfg, tmp_path, capsys):
    freeze(NOW)
    assert run(cfg, "export-context", "--out", tmp_path / "x") == 3  # database exists, plan not initialised
    assert "plan_not_initialized" in capsys.readouterr().err
    missing = Config(data_dir=tmp_path / "nowhere")
    assert (
        cli.main(["--data-dir", str(missing.data_dir), "export-context", "--out", str(tmp_path / "y")]) == 2
    )
    err = capsys.readouterr().err
    assert "数据库不存在" in err and "提示" in err
    assert not missing.data_dir.exists(), "a read-only command must not create a data directory"
    build_scenario(conn)
    (tmp_path / "file").write_text("x")
    assert run(cfg, "export-context", "--out", tmp_path / "file") == 2
    assert run(cfg, "export-context", "--out", tmp_path / "z", "--days-forward", "500") == 3
    assert "days_forward" in capsys.readouterr().err


def test_export_does_not_change_the_database(scenario, cfg, tmp_path):
    before = fingerprint(
        scenario,
        ("plan_versions", "plan_blocks", "records", "day_logs", "settings", "audit_log", "proposals"),
    )
    run(cfg, "export-context", "--out", tmp_path / "o", "--include-notes", "--include-reviews")
    assert (
        fingerprint(
            scenario,
            ("plan_versions", "plan_blocks", "records", "day_logs", "settings", "audit_log", "proposals"),
        )
        == before
    )


# =========================================================================== submit-proposal


def test_submit_proposal_prints_the_preview_and_where_to_confirm(scenario, cfg, tmp_path, capsys):
    body = good_proposal()
    before = fingerprint(scenario)
    assert run(cfg, "submit-proposal", write(tmp_path, body)) == 0
    out = capsys.readouterr().out
    assert f"提案 {body['proposal_id']}" in out
    assert "待确认（pending）" in out and "有效" in out
    assert "新增 1" in out and "+30" in out
    assert f"http://127.0.0.1:8765/ai?proposal={body['proposal_id']}" in out
    assert "不会修改计划" in out
    row = scenario.execute("SELECT status, source FROM proposals").fetchone()
    assert (row["status"], row["source"]) == ("pending", "cli")
    assert fingerprint(scenario) == before and planread.current_plan_version(scenario) == 1
    audit = scenario.execute("SELECT actor, action FROM audit_log WHERE entity = 'proposal'").fetchone()
    assert (audit["actor"], audit["action"]) == ("api", "create")


def test_the_preview_url_follows_the_configured_port(scenario, cfg, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LEARNING_OS_PORT", "9123")
    body = good_proposal()
    assert run(cfg, "submit-proposal", write(tmp_path, body)) == 0
    assert f"http://127.0.0.1:9123/ai?proposal={body['proposal_id']}" in capsys.readouterr().out


def test_submitting_twice_is_idempotent(scenario, cfg, tmp_path, capsys):
    path = write(tmp_path, good_proposal())
    assert run(cfg, "submit-proposal", path) == 0
    capsys.readouterr()
    assert run(cfg, "submit-proposal", path) == 0
    assert "重复提交" in capsys.readouterr().out
    assert proposal_count(scenario) == 1


def test_submit_exit_codes(scenario, cfg, tmp_path, capsys):
    # 3: refused outright (nothing stored)
    forbidden = good_proposal()
    forbidden["operations"][0]["override"] = True
    assert run(cfg, "submit-proposal", write(tmp_path, forbidden, "f.json")) == 3
    err = capsys.readouterr().err
    assert "forbidden_field" in err and "operations[0].override" in err
    broken = tmp_path / "broken.json"
    broken.write_text("{ not json", encoding="utf-8")
    assert run(cfg, "submit-proposal", broken) == 3
    assert "invalid_json" in capsys.readouterr().err
    huge = tmp_path / "huge.json"
    huge.write_bytes(b" " * (600 * 1024))
    assert run(cfg, "submit-proposal", huge) == 3
    body = good_proposal()
    assert run(cfg, "submit-proposal", write(tmp_path, body, "a.json")) == 0
    changed = dict(body, summary="换了个说法")
    assert run(cfg, "submit-proposal", write(tmp_path, changed, "b.json")) == 3
    assert "proposal_id_conflict" in capsys.readouterr().err
    # 4: stored, but it cannot be applied
    protected = make_proposal(1, [update_op(bid("2026-10-14", "wed-51046"), title="改")])
    assert run(cfg, "submit-proposal", write(tmp_path, protected, "p.json")) == 4
    printed = capsys.readouterr().out
    assert "无效" in printed and "protected_block" in printed
    plan_service.apply_operations(
        scenario, [add_op("2026-10-15", "20:00", "20:30", "x", "coding")], actor="user", source="manual"
    )
    stale = good_proposal()
    assert run(cfg, "submit-proposal", write(tmp_path, stale, "s.json")) == 4
    assert "旧的计划版本" in capsys.readouterr().out
    # 2: usage
    assert run(cfg, "submit-proposal", tmp_path / "missing.json") == 2
    assert "找不到提案文件" in capsys.readouterr().err
    assert proposal_count(scenario) == 3


def test_there_is_no_command_that_applies_a_proposal(scenario, cfg, tmp_path, capsys):
    body = good_proposal()
    run(cfg, "submit-proposal", write(tmp_path, body))
    for verb in ("apply", "confirm", "approve"):
        with pytest.raises(SystemExit) as info:
            run(cfg, verb, body["proposal_id"])
        assert info.value.code == 2
    assert not any(action.dest == "apply" for action in cli.build_parser()._actions)
    assert planread.current_plan_version(scenario) == 1


# =========================================================================== token, openapi, entry point


def test_token_show_and_rotate(app, cfg, capsys, conn):
    token = security.read_token(cfg)
    assert run(cfg, "token", "show") == 0
    shown = capsys.readouterr()
    assert shown.out.strip() == token and token not in shown.err

    old_client = make_client(app, cfg, "token")
    assert old_client.get("/api/v1/health").status_code == 200

    assert run(cfg, "token", "rotate") == 0
    rotated = capsys.readouterr()
    new = rotated.out.strip()
    assert new != token and new == security.read_token(cfg) and len(new) >= 32
    assert "旧 token 已立即失效" in rotated.err
    assert old_client.get("/api/v1/ai/prompt").status_code == 401
    fresh = make_client(app, cfg, "token")
    assert fresh.get("/api/v1/ai/prompt").status_code == 200
    audit = conn.execute("SELECT actor, action, note FROM audit_log WHERE entity = 'token'").fetchall()
    assert [(a["actor"], a["action"]) for a in audit] == [("user", "rotate")]
    assert new not in json.dumps([tuple(a) for a in audit]) and token not in json.dumps(
        [tuple(a) for a in audit]
    )
    mode = cfg.token_path.stat().st_mode & 0o777
    assert mode == 0o600


def test_token_show_without_a_token_is_a_usage_error(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli.main(["--data-dir", str(empty), "token", "show"]) == 2
    assert "还没有生成 API token" in capsys.readouterr().err
    assert cli.main(["--data-dir", str(tmp_path / "nope"), "token", "rotate"]) == 2


def test_token_output_is_the_only_place_a_secret_is_printed(scenario, cfg, tmp_path, capsys):
    token = security.read_token(cfg)
    assert token
    run(cfg, "export-context", "--out", tmp_path / "e")
    run(cfg, "submit-proposal", write(tmp_path, good_proposal()))
    run(cfg, "schemas", "--out", tmp_path / "s")
    captured = capsys.readouterr()
    assert token not in captured.out + captured.err


def test_openapi_command_delegates_to_the_dumper(cfg, tmp_path):
    target = tmp_path / "openapi.json"
    assert run(cfg, "openapi", "--out", target) == 0
    doc = json.loads(target.read_text(encoding="utf-8"))
    assert "/api/v1/ai/proposals" in doc["paths"] and "/api/v1/ai/context" in doc["paths"]


def test_module_entry_point_in_a_real_subprocess(tmp_path):
    py = sys.executable
    helped = subprocess.run(
        [py, "-m", "app.cli", "--help"], cwd=BACKEND, capture_output=True, text=True, timeout=60
    )
    assert helped.returncode == 0 and "export-context" in helped.stdout and "submit-proposal" in helped.stdout
    out = tmp_path / "schemas"
    done = subprocess.run(
        [py, "-m", "app.cli", "schemas", "--out", str(out)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0 and (out / "proposal.schema.json").is_file()
    missing = subprocess.run(
        [py, "-m", "app.cli", "--data-dir", str(tmp_path / "none"), "token", "show"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert missing.returncode == 2 and "Traceback" not in missing.stderr and "错误" in missing.stderr


def test_real_clock_round_trip_in_subprocesses(tmp_path, monkeypatch):
    """No frozen clock: a fresh data dir, a plan starting this week, export then submit through the real entry point."""
    data = tmp_path / "data"
    cfg = Config(data_dir=data)
    conn = connect(cfg.db_path)
    migrate(conn)
    today = timeutil.local_today("America/Chicago")
    init_default_plan(conn, timeutil.week_start(today))
    tomorrow = timeutil.add_days(today, 1)
    conn.close()
    env = {"PATH": "/usr/bin:/bin", "LEARNING_OS_DATA_DIR": str(data), "LEARNING_OS_PORT": "8899"}
    py = sys.executable
    exported = subprocess.run(
        [py, "-m", "app.cli", "export-context", "--out", str(tmp_path / "ctx")],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert exported.returncode == 0, exported.stderr
    ctx = json.loads((tmp_path / "ctx" / "context.json").read_text(encoding="utf-8"))
    assert ctx["today"] == today and ctx["allowed_range"]["start_date"] == tomorrow
    body = {
        **ctx["proposal_header"],
        "proposal_id": "0c9e4d1a-7b2f-4a63-8d15-3e6f1a9b5c27",
        "summary": "真实时钟下的提交",
        "operations": [add_op(tomorrow, "20:00", "20:30", "真实时钟加练", "coding", "端到端")],
    }
    submitted = subprocess.run(
        [py, "-m", "app.cli", "submit-proposal", str(write(tmp_path, body))],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert submitted.returncode == 0, submitted.stdout + submitted.stderr
    assert "http://127.0.0.1:8899/ai?proposal=0c9e4d1a-7b2f-4a63-8d15-3e6f1a9b5c27" in submitted.stdout


def test_the_cli_and_the_api_share_one_code_path(scenario, cfg, tmp_path, client):
    """A proposal submitted by the CLI is the same stored object the HTTP API previews and can apply."""
    body = good_proposal()
    assert run(cfg, "submit-proposal", write(tmp_path, body)) == 0
    detail = client.get(f"/api/v1/ai/proposals/{body['proposal_id']}")
    assert detail.status_code == 200 and detail.json()["proposal"]["source"] == "cli"
    assert detail.json()["validity"] == "valid"
    assert (
        client.post(f"/api/v1/ai/proposals/{body['proposal_id']}/apply", json={"confirm": True}).status_code
        == 200
    )
    assert planread.current_plan_version(scenario) == 2
    assert create_app  # the app factory is importable next to the CLI
