"""AI plan proposals: strict intake, storage apart from the plan, fresh previews, confirmed atomic apply.

The lifecycle is  submit (token or browser)  ->  pending  ->  apply (browser + explicit confirm only)  ->  applied,
or reject.  A proposal is DATA: it is validated against the same operation models the web UI uses, stored in the
`proposals` table (never in plan tables), and previewed by running `plan.apply_operations(dry_run=True)` against the
CURRENT plan every time it is looked at. Applying it goes through the very same `plan.apply_operations`, inside one
transaction, with `actor='proposal'` (so course protection, rest time, history and range rules are enforced by the
plan engine and `allow_protected` can never be set). Nothing in this module writes plan tables, effort records,
reviews or settings.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import re
import sqlite3
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from .. import db, timeutil
from ..constants import MAX_PROPOSAL_BYTES
from ..errors import _VALIDATION_ZH, AppError
from ..schemas.ops import parse_operations
from ..schemas.plan import ApplyIssue, ApplyResult
from ..schemas.proposal import Proposal, ProposalEnvelope
from ..security import Principal
from . import audit, planread
from . import plan as plan_service
from . import settings as settings_service

_LIST = builtins.list  # this module exports a function called `list`; never call the builtin by its bare name

SOURCES = ("api", "cli", "ui")
STATUSES = ("pending", "applied", "rejected")
MAX_PENDING = 100
MAX_JSON_DEPTH = 16
MAX_REPORTED_PATHS = 20

# Keys that look like a request for extra privilege. They are rejected wherever they appear (top level, inside
# an operation, inside `changes`), with their own message, instead of being ignored: an AI must never be able to
# "authorise" itself with a flag.
_PRIVILEGE_TOKENS = frozenset(
    {
        "override",
        "overrides",
        "overridden",
        "force",
        "forced",
        "confirm",
        "confirmed",
        "confirmation",
        "acknowledge",
        "acknowledged",
        "ack",
        "protected",
        "unprotect",
        "unprotected",
        "bypass",
        "unlock",
        "sudo",
        "admin",
        "authorized",
        "authorised",
        "approve",
        "approved",
        "skip",
        "ignore",
        "allow",
        "dry",
    }
)
_CAMEL_SPLIT = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_KEY_SPLIT = re.compile(r"[^a-z0-9]+")


# =========================================================================== intake


class _DuplicateKey(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _reject_duplicates(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(key)
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise ValueError(f"不允许使用 {name}")


def _invalid(code: str, message: str, hint: str, *, status: int = 422, **details: Any) -> AppError:
    return AppError(code, message, hint, status=status, details=details or None)


def _read_object(raw: bytes | str | Mapping[str, Any]) -> dict[str, Any]:
    """Bytes / text / dict -> a JSON object, strictly: size limit, no duplicate keys, no NaN, objects only."""
    if isinstance(raw, Mapping):
        try:
            text = json.dumps(raw, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise _invalid("invalid_json", f"提案不能转成 JSON：{exc}", "请提供普通的 JSON 数据。") from None
    elif isinstance(raw, bytes | bytearray):
        if len(raw) > MAX_PROPOSAL_BYTES:
            raise _too_large(len(raw))
        try:
            text = bytes(raw).decode("utf-8-sig")
        except UnicodeDecodeError:
            raise _invalid(
                "invalid_json", "提案文件不是有效的 UTF-8 文本。", "请用 UTF-8 编码保存 JSON 文件后重试。"
            ) from None
    elif isinstance(raw, str):
        text = raw.lstrip("﻿")
    else:
        raise _invalid("invalid_json", "提案必须是 JSON 文本或对象。", "请提交 JSON。")
    if len(text.encode("utf-8")) > MAX_PROPOSAL_BYTES:
        raise _too_large(len(text.encode("utf-8")))
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise _invalid(
            "invalid_json",
            f"提案不是合法的 JSON：第 {exc.lineno} 行第 {exc.colno} 列附近（{exc.msg}）。",
            "请检查逗号、引号和括号；也可以先用 JSON 校验工具检查。",
            line=exc.lineno,
            column=exc.colno,
        ) from None
    except _DuplicateKey as exc:
        raise _invalid(
            "invalid_json",
            f"提案里有重复的键 {exc.key!r}，含义不明确，已拒绝。",
            "同一个对象里每个键只能出现一次。",
            key=exc.key,
        ) from None
    except RecursionError:
        raise _invalid("invalid_json", "提案嵌套层数过多。", "请使用文档规定的结构。") from None
    except ValueError as exc:
        raise _invalid(
            "invalid_json", f"提案包含不允许的内容：{exc}。", "JSON 里不能出现 NaN 或 Infinity。"
        ) from None
    if not isinstance(data, dict):
        raise _invalid(
            "invalid_proposal",
            "提案必须是一个 JSON 对象。",
            "最外层应是 {...}，字段见 GET /api/v1/ai/schema/proposal。",
        )
    return data


def _too_large(size: int) -> AppError:
    return AppError(
        "payload_too_large",
        f"提案大小 {size // 1024} KB，超过上限 {MAX_PROPOSAL_BYTES // 1024} KB。",
        "请拆成几份较小的提案（每份最多 200 个操作）。",
        status=413,
        details={"limit_bytes": MAX_PROPOSAL_BYTES, "size_bytes": size},
    )


def _is_privileged_key(key: str) -> bool:
    words = {w for w in _KEY_SPLIT.split(_CAMEL_SPLIT.sub("_", key).lower()) if w}
    return bool(words & _PRIVILEGE_TOKENS)


def _walk_paths(data: Any) -> Iterable[tuple[str, str]]:
    """(path, key) of every object key, iteratively, so hostile nesting cannot exhaust the stack."""
    stack: _LIST[tuple[str, Any, int]] = [("", data, 0)]
    while stack:
        path, node, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            raise _invalid("invalid_proposal", "提案的嵌套层数过多。", "请使用文档规定的结构，不要多层嵌套。")
        if isinstance(node, dict):
            for key, value in node.items():
                child = f"{path}.{key}" if path else str(key)
                yield child, str(key)
                stack.append((child, value, depth + 1))
        elif isinstance(node, _LIST):
            for index, item in enumerate(node):
                stack.append((f"{path}[{index}]", item, depth + 1))


def _privileged_paths(data: Mapping[str, Any]) -> _LIST[str]:
    return sorted(path for path, key in _walk_paths(data) if _is_privileged_key(key))


def _loc_path(loc: Iterable[Any]) -> str:
    text = ""
    for part in loc:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


def _envelope_message(err: Mapping[str, Any]) -> str:
    etype = err.get("type", "")
    loc = err.get("loc", ())
    last = str(loc[-1]) if loc else ""
    ctx = err.get("ctx") or {}
    if etype in ("value_error", "assertion_error"):
        return str(err.get("msg", "")).removeprefix("Value error, ").removeprefix("Assertion failed, ")
    if etype == "extra_forbidden":
        return "不被允许的字段（提案不接受任何未知字段）。"
    if etype == "literal_error" and last == "schema_version":
        return 'schema_version 目前只能是 "1.0"。'
    if etype == "literal_error":
        return f"取值不在允许的范围内（可选：{ctx.get('expected', '')}）。"
    if etype == "string_pattern_mismatch" and last == "proposal_id":
        return "proposal_id 必须是 UUID，例如 3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14。"
    if etype == "string_pattern_mismatch" and last in ("start_date", "end_date"):
        return "日期格式应为 YYYY-MM-DD，例如 2026-10-06。"
    if etype in ("greater_than_equal", "greater_than") and last == "base_plan_version":
        return "base_plan_version 至少为 1（取自导出上下文的 plan_version）。"
    if etype in ("int_type", "int_parsing", "int_from_float") and last == "base_plan_version":
        return "base_plan_version 必须是整数。"
    if etype == "string_too_long":
        return f"文本太长（最多 {ctx.get('max_length', '?')} 个字符）。"
    if etype == "string_too_short":
        return "不能为空。"
    return _VALIDATION_ZH.get(etype) or str(err.get("msg", "值不合法"))


def validate_payload(data: Mapping[str, Any], expected_timezone: str | None = None) -> dict[str, Any]:
    """Validate a parsed proposal object completely and return its normalised payload.

    Every problem in the document is collected and reported together in ONE AppError (422), so nothing is fixed
    by guesswork and the sender can correct the whole file in one go. Ordinary, well-formed proposals that are
    merely not applicable right now (stale, protected course, conflicts) pass here and are judged by the preview.
    """
    problems: _LIST[tuple[str, str]] = []
    privileged = _privileged_paths(data)
    for path in privileged:
        problems.append(
            (
                path,
                "权限/覆盖类字段不被接受（override、force、confirm、allow_protected 等不会被当作授权）。",
            )
        )
    skip = set(privileged)

    envelope_input = dict(data)
    operations = data.get("operations")
    if isinstance(operations, _LIST):
        envelope_input["operations"] = [{}]  # operations are judged (and reported) by parse_operations below
    try:
        ProposalEnvelope.model_validate(envelope_input)
    except ValidationError as exc:
        for err in exc.errors():
            path = _loc_path(err.get("loc", ()))
            if path not in skip:
                problems.append((path, _envelope_message(err)))

    if isinstance(operations, _LIST):
        try:
            parse_operations(operations, actor="proposal")
        except AppError as exc:
            for item in exc.details.get("errors", []):
                if item["path"] not in skip:
                    problems.append((item["path"], item["message"]))

    if (
        expected_timezone is not None
        and isinstance(data.get("timezone"), str)
        and data["timezone"] != expected_timezone
    ):
        problems.append(
            (
                "timezone",
                f"提案的时区 {data['timezone']} 与应用设置的时区 {expected_timezone} 不一致。",
            )
        )

    if problems:
        raise _proposal_error(problems, bool(privileged))

    proposal = Proposal.model_validate(data)
    payload = proposal.model_dump(mode="json", exclude_unset=True)
    if payload.get("allowed_range") is None:
        payload.pop("allowed_range", None)
    return payload


def _proposal_error(problems: _LIST[tuple[str, str]], privileged: bool) -> AppError:
    seen: set[tuple[str, str]] = set()
    unique = [p for p in problems if not (p in seen or seen.add(p))]
    lines = [f"{path or '(根)'}：{message}" for path, message in unique]
    shown = "；".join(lines[:MAX_REPORTED_PATHS])
    more = f"（另有 {len(lines) - MAX_REPORTED_PATHS} 处）" if len(lines) > MAX_REPORTED_PATHS else ""
    if privileged:
        paths = "、".join(path for path, message in unique if "权限/覆盖" in message)
        message = f"提案里有不允许的权限/覆盖类字段：{paths}。这类字段不会被当作授权，请删除后重新提交。"
        code = "forbidden_field"
    else:
        code = "invalid_proposal"
        message = (
            f"提案内容有误：{lines[0]}"
            if len(lines) == 1
            else f"提案内容有 {len(lines)} 处错误，首个：{lines[0]}"
        )
    return AppError(
        code,
        message,
        "请按提示修改整份提案后重新提交（字段说明见 GET /api/v1/ai/schema/proposal 和 docs/AGENT_API.md）；"
        "有问题的提案不会被部分接受。",
        status=422,
        details={
            "errors": [{"path": path, "message": message} for path, message in unique[:50]],
            "summary": shown + more,
        },
    )


def parse_proposal(
    raw: bytes | str | Mapping[str, Any], expected_timezone: str | None = None
) -> dict[str, Any]:
    """Raw bytes/text/dict -> normalised payload dict, or one AppError. Pure: touches no database."""
    return validate_payload(_read_object(raw), expected_timezone)


def canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def payload_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


# =========================================================================== rows


def _not_found(proposal_id: str) -> AppError:
    return AppError(
        "proposal_not_found",
        f"找不到提案 {proposal_id}。",
        "请从提案列表中选择，或重新提交。",
        status=404,
        details={"proposal_id": proposal_id},
    )


def _row(conn: sqlite3.Connection, proposal_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (str(proposal_id).lower(),)).fetchone()
    if row is None:
        raise _not_found(str(proposal_id))
    return row


def _payload(row: sqlite3.Row) -> dict[str, Any]:
    return json.loads(row["payload_json"])


def _superseded_by(conn: sqlite3.Connection, proposal_id: str) -> str | None:
    found = conn.execute(
        "SELECT id FROM proposals WHERE rebased_from = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (proposal_id,),
    ).fetchone()
    return found["id"] if found else None


def _info(conn: sqlite3.Connection, row: sqlite3.Row, *, with_payload: bool) -> dict[str, Any]:
    payload = _payload(row)
    info = {
        "id": row["id"],
        "status": row["status"],
        "source": row["source"],
        "summary": row["summary"],
        "base_plan_version": row["base_plan_version"],
        "operation_count": len(payload.get("operations", [])),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "applied_version": row["applied_version"],
        "applied_at": row["applied_at"],
        "rejected_at": row["rejected_at"],
        "rebased_from": row["rebased_from"],
        "superseded_by": _superseded_by(conn, row["id"]),
        "payload_sha256": row["payload_sha256"],
        "payload": payload if with_payload else None,
    }
    return info


def preview_url(proposal_id: str) -> str:
    return f"/ai?proposal={proposal_id}"


# =========================================================================== previews


def _engine_range(payload: Mapping[str, Any]) -> dict[str, str] | None:
    declared = payload.get("allowed_range")
    return {"start": declared["start_date"], "end": declared["end_date"]} if declared else None


def _run(
    conn: sqlite3.Connection,
    payload: Mapping[str, Any],
    *,
    dry_run: bool,
    acknowledged: Sequence[str] = (),
) -> ApplyResult:
    """The one call into the plan engine, for previews and for the real apply alike."""
    return plan_service.apply_operations(
        conn,
        payload["operations"],
        actor="proposal",
        source="proposal",
        reason=payload["summary"],
        summary=f"AI 提案：{payload['summary']}"[:500],
        base_version=payload["base_plan_version"],
        acknowledged_warnings=acknowledged,
        allow_protected=False,
        proposal_id=payload["proposal_id"],
        dry_run=dry_run,
        allowed_range=_engine_range(payload),
    )


def _future_version_issue(base: int, current: int) -> ApplyIssue:
    return ApplyIssue(
        code="future_plan_version",
        message=f"提案基于计划版本 {base}，但当前计划只有版本 {current}：这份提案不是基于这个应用的数据生成的。",
        hint="请重新导出上下文，让 AI 基于最新的 plan_version 重新生成提案。",
        details={"base_version": base, "current_version": current},
    )


def _dry_run(conn: sqlite3.Connection, payload: Mapping[str, Any]) -> ApplyResult:
    current = planread.current_plan_version(conn)
    if payload["base_plan_version"] > current:
        return ApplyResult(
            ok=False,
            dry_run=True,
            base_version=current,
            errors=[_future_version_issue(payload["base_plan_version"], current)],
        )
    return _run(conn, payload, dry_run=True)


def _totals(result: ApplyResult) -> dict[str, int]:
    done = [op for op in result.operations if op.ok]
    return {
        "operations": len(result.operations),
        "blocks_added": sum(1 for op in done if op.op == "add_block"),
        "blocks_updated": sum(1 for op in done if op.op == "update_block"),
        "blocks_cancelled": sum(1 for op in done if op.op == "cancel_block"),
        "template_sets_created": sum(
            1
            for op in done
            for change in op.changes
            if change.entity == "template_set" and change.op == "create"
        ),
        "net_work_minutes_delta": sum(load.delta_minutes for load in result.daily_load),
    }


def _validity(result: ApplyResult) -> str:
    codes = {issue.code for issue in result.errors}
    if "stale_plan_version" in codes:
        return "stale"
    return "invalid" if result.errors else "valid"


def _preview_from_result(
    payload: Mapping[str, Any], result: ApplyResult, current: int, *, pending: bool
) -> dict[str, Any]:
    """The API-facing preview. `warnings_require_ack` is not a blocking error here: it is reported as needs_ack."""
    blocking = [issue for issue in result.errors if issue.code != "warnings_require_ack"]
    shaped = result.model_copy(update={"errors": blocking})
    reasons = {index: op.get("reason") for index, op in enumerate(payload["operations"])}
    declared = payload.get("allowed_range")
    return {
        "validity": _validity(shaped) if pending else None,
        "current_plan_version": current,
        "base_plan_version": payload["base_plan_version"],
        "allowed_range": {
            "declared": declared is not None,
            "start_date": declared["start_date"] if declared else None,
            "end_date": declared["end_date"] if declared else None,
        },
        "errors": [issue.model_dump(mode="json") for issue in blocking],
        "warnings": [w.model_dump(mode="json") for w in result.warnings],
        "needs_ack": _LIST(result.needs_ack) if not blocking else [],
        "operations": [
            {**op.model_dump(mode="json"), "reason": reasons.get(op.index)} for op in result.operations
        ],
        "daily_load": [d.model_dump(mode="json") for d in result.daily_load],
        "weekly_load": [w.model_dump(mode="json") for w in result.weekly_load],
        "skipped": [s.model_dump(mode="json") for s in result.skipped],
        "totals": _totals(result),
    }


def _stored_result(row: sqlite3.Row) -> ApplyResult | None:
    if not row["last_preview_json"]:
        return None
    return ApplyResult.model_validate(json.loads(row["last_preview_json"]))


def get_with_preview(conn: sqlite3.Connection, proposal_id: str) -> dict[str, Any]:
    """Proposal + a preview recomputed against the CURRENT plan. Never writes (the dry run rolls back).

    Applied proposals show the result recorded when they were applied; rejected ones show their last preview.
    Both have validity None: only a pending proposal can be valid, invalid or stale.
    """
    row = _row(conn, proposal_id)
    payload = _payload(row)
    current = planread.current_plan_version(conn)
    if row["status"] == "pending":
        result = _dry_run(conn, payload)
        preview = _preview_from_result(payload, result, current, pending=True)
    else:
        result = _stored_result(row) or ApplyResult(
            ok=row["status"] == "applied", dry_run=False, base_version=current
        )
        preview = _preview_from_result(payload, result, current, pending=False)
        if row["status"] == "applied":
            preview["errors"], preview["needs_ack"] = [], []
    return {"proposal": _info(conn, row, with_payload=True), **preview}


# =========================================================================== create


def _require_plan(conn: sqlite3.Connection) -> None:
    if not settings_service.has(conn, "plan"):
        raise AppError(
            "plan_not_initialized",
            "还没有初始化学习计划，无法接收提案。",
            "请先在应用里选择计划起始日期并生成计划，再导出上下文。",
            status=409,
        )


def _fresh_preview(conn: sqlite3.Connection, proposal_id: str) -> dict[str, Any]:
    return {k: v for k, v in get_with_preview(conn, proposal_id).items() if k != "proposal"}


def _create_response(row: sqlite3.Row, *, idempotent: bool, preview: dict[str, Any]) -> dict[str, Any]:
    return {
        "proposal_id": row["id"],
        "status": row["status"],
        "idempotent": idempotent,
        "validity": preview["validity"],
        "preview": preview,
        "preview_url": preview_url(row["id"]),
    }


def create(
    conn: sqlite3.Connection,
    raw: bytes | str | Mapping[str, Any],
    source: str,
    principal: Principal,
) -> dict[str, Any]:
    """Validate, store as 'pending' (never in the plan) and preview a proposal.

    * malformed input (bad JSON, unknown fields, privilege flags, wrong types, too large, wrong timezone) is
      rejected as a whole with 4xx and nothing is stored;
    * a well-formed proposal that cannot be applied right now (stale, protected course, conflict, out of range) IS
      stored, with `validity` explaining why, so the user can see and reject it;
    * the same proposal_id with an identical normalised payload returns the existing proposal (`idempotent: true`),
      whatever its status; the same id with a different payload is 409 proposal_id_conflict; a decided (applied or
      rejected) id is never re-created.
    """
    if source not in SOURCES:
        raise ValueError(f"未知的提案来源：{source!r}")
    timezone = settings_service.timezone(conn)
    payload = parse_proposal(raw, timezone)
    digest = payload_sha256(payload)
    proposal_id = payload["proposal_id"]
    with db.tx(conn):
        _require_plan(conn)
        existing = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        if existing is not None:
            if existing["payload_sha256"] != digest:
                raise AppError(
                    "proposal_id_conflict",
                    f"proposal_id {proposal_id} 已经存在，但内容与之前提交的不同。",
                    "同一个 proposal_id 只能对应同一份内容；修改后的提案请生成新的 UUID 再提交。",
                    status=409,
                    details={"proposal_id": proposal_id, "status": existing["status"]},
                )
            return _create_response(existing, idempotent=True, preview=_fresh_preview(conn, existing["id"]))
        pending = int(conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0])
        if pending >= MAX_PENDING:
            raise AppError(
                "too_many_pending",
                f"待确认的提案已有 {pending} 份（上限 {MAX_PENDING}）。",
                "请先在 AI 协作页拒绝或应用一些提案。",
                status=409,
            )
        now = timeutil.now_utc_str()
        result = _dry_run(conn, payload)
        conn.execute(
            "INSERT INTO proposals(id, status, source, payload_json, payload_sha256, base_plan_version, summary, "
            "created_at, updated_at, last_preview_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                proposal_id,
                "pending",
                source,
                canonical_json(payload),
                digest,
                payload["base_plan_version"],
                payload["summary"],
                now,
                now,
                result.model_dump_json(),
            ),
        )
        audit.log(
            conn,
            "proposal",
            proposal_id,
            "create",
            principal.actor,
            after={
                "source": source,
                "base_plan_version": payload["base_plan_version"],
                "operations": len(payload["operations"]),
                "payload_sha256": digest,
            },
            note=payload["summary"][:200],
        )
        preview = _preview_from_result(payload, result, planread.current_plan_version(conn), pending=True)
        return _create_response(_row(conn, proposal_id), idempotent=False, preview=preview)


# =========================================================================== decisions


def _require_browser(principal: Principal) -> None:
    if principal.kind != "browser":
        raise AppError(
            "token_scope",
            "该操作只能由本人在应用界面中确认，API token 无权执行。",
            "API token 只能读取上下文和提交计划调整提案；请在浏览器中打开 Learning OS 完成确认。",
            status=403,
        )


def _applied_response(conn: sqlite3.Connection, row: sqlite3.Row, *, idempotent: bool) -> dict[str, Any]:
    result = _stored_result(row) or ApplyResult(
        ok=True,
        dry_run=False,
        new_version=row["applied_version"],
        base_version=max(int(row["applied_version"] or 1) - 1, 0),
    )
    return {
        "proposal_id": row["id"],
        "status": "applied",
        "idempotent": idempotent,
        "applied_version": row["applied_version"],
        "plan_version": planread.current_plan_version(conn),
        "result": result.model_dump(mode="json"),
    }


def _raise_unless_ok(result: ApplyResult) -> None:
    """plan.raise_for_result, with the acknowledgement hint pointing at THIS endpoint's field name."""
    try:
        plan_service.raise_for_result(result)
    except AppError as exc:
        if exc.code == "warnings_require_ack":
            exc.hint = (
                "请先看过预览里的提醒，再在 apply 请求的 acknowledged_warnings 里带上这些代码："
                + "、".join(result.needs_ack)
                + "；应用不会替你自动放行。"
            )
        raise


def apply(
    conn: sqlite3.Connection,
    proposal_id: str,
    acknowledged_warnings: Iterable[str],
    principal: Principal,
) -> dict[str, Any]:
    """Apply a pending proposal: browser principal only; ONE transaction; all operations or none.

    Re-validates against the current plan (stale versions and every blocking error refuse), requires each
    ack-required warning code to be in `acknowledged_warnings` (supplied by the browser request, never read from
    the proposal) and records the resulting plan version. Applying an already applied proposal returns what was
    recorded and creates nothing.
    """
    _require_browser(principal)
    acknowledged = sorted({str(code) for code in acknowledged_warnings})
    with db.tx(conn):
        row = _row(conn, proposal_id)
        if row["status"] == "applied":
            return _applied_response(conn, row, idempotent=True)
        if row["status"] == "rejected":
            raise AppError(
                "proposal_rejected",
                "这份提案已经被拒绝，不能再应用。",
                "如需采用它，请点击「基于最新版本重新预览」生成新的提案后再确认。",
                status=409,
                details={"proposal_id": row["id"]},
            )
        payload = _payload(row)
        current = planread.current_plan_version(conn)
        if payload["base_plan_version"] > current:
            _raise_unless_ok(
                ApplyResult(
                    ok=False,
                    dry_run=False,
                    base_version=current,
                    errors=[_future_version_issue(payload["base_plan_version"], current)],
                )
            )
        result = _run(conn, payload, dry_run=False, acknowledged=acknowledged)
        _raise_unless_ok(result)
        stamp = timeutil.now_utc_str()
        updated = conn.execute(
            "UPDATE proposals SET status = 'applied', applied_version = ?, applied_at = ?, updated_at = ?, "
            "last_preview_json = ? WHERE id = ? AND status = 'pending'",
            (result.new_version, stamp, stamp, result.model_dump_json(), row["id"]),
        )
        if updated.rowcount != 1:
            raise AppError(
                "proposal_conflict", "提案状态刚刚被改变，请刷新后重试。", "请刷新页面。", status=409
            )
        audit.log(
            conn,
            "proposal",
            row["id"],
            "apply",
            principal.actor,
            after={
                "applied_version": result.new_version,
                "acknowledged_warnings": acknowledged,
                "operations": len(payload["operations"]),
            },
            note=(row["summary"] or "")[:200],
        )
        return _applied_response(conn, _row(conn, row["id"]), idempotent=False)


def reject(conn: sqlite3.Connection, proposal_id: str, principal: Principal) -> dict[str, Any]:
    """Mark a pending proposal rejected (kept for the record, never applied). Rejecting twice is a no-op."""
    _require_browser(principal)
    with db.tx(conn):
        row = _row(conn, proposal_id)
        if row["status"] == "rejected":
            return {"proposal_id": row["id"], "status": "rejected", "idempotent": True}
        if row["status"] == "applied":
            raise AppError(
                "proposal_already_applied",
                "这份提案已经应用，不能再拒绝。",
                "如需回退，请在周计划页使用「撤销最近一次修改」。",
                status=409,
                details={"proposal_id": row["id"], "applied_version": row["applied_version"]},
            )
        stamp = timeutil.now_utc_str()
        conn.execute(
            "UPDATE proposals SET status = 'rejected', rejected_at = ?, updated_at = ? WHERE id = ?",
            (stamp, stamp, row["id"]),
        )
        audit.log(conn, "proposal", row["id"], "reject", principal.actor, note=(row["summary"] or "")[:200])
        return {"proposal_id": row["id"], "status": "rejected", "idempotent": False}


def rebase(conn: sqlite3.Connection, proposal_id: str, principal: Principal) -> dict[str, Any]:
    """Clone the operations into a NEW pending proposal on the current plan version and preview it.

    The old proposal is left untouched. Repeating the call returns the clone that already exists for the
    current version instead of creating another. Applied proposals cannot be rebased.
    """
    _require_browser(principal)
    with db.tx(conn):
        _require_plan(conn)
        row = _row(conn, proposal_id)
        if row["status"] == "applied":
            raise AppError(
                "proposal_already_applied",
                "这份提案已经应用过，不需要重新预览。",
                "如需再次调整，请重新导出上下文并让 AI 生成新的提案。",
                status=409,
                details={"proposal_id": row["id"]},
            )
        descendant = conn.execute(
            "WITH RECURSIVE d(id, status, applied_version) AS ("
            " SELECT id, status, applied_version FROM proposals WHERE rebased_from = ?"
            " UNION ALL SELECT p.id, p.status, p.applied_version FROM proposals p JOIN d ON p.rebased_from = d.id)"
            " SELECT id, applied_version FROM d WHERE status = 'applied' LIMIT 1",
            (row["id"],),
        ).fetchone()
        if descendant is not None:
            raise AppError(
                "proposal_already_applied",
                f"这份提案的内容已经通过重新预览生成的提案 {descendant['id']} 应用过（计划版本 {descendant['applied_version']}）。",
                "再次重新预览会重复应用同样的修改。如需继续调整，请重新导出上下文并让 AI 生成新的提案。",
                status=409,
                details={"proposal_id": row["id"], "applied_as": descendant["id"]},
            )
        current = planread.current_plan_version(conn)
        existing = conn.execute(
            "SELECT * FROM proposals WHERE rebased_from = ? AND status = 'pending' AND base_plan_version = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (row["id"], current),
        ).fetchone()
        if existing is not None:
            fresh = _create_response(existing, idempotent=True, preview=_fresh_preview(conn, existing["id"]))
            return {**fresh, "rebased_from": row["id"]}
        pending = int(conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0])
        if pending >= MAX_PENDING:
            raise AppError(
                "too_many_pending",
                f"待确认的提案已有 {pending} 份（上限 {MAX_PENDING}）。",
                "请先拒绝或应用一些提案。",
                status=409,
            )
        payload = {**_payload(row), "proposal_id": str(uuid.uuid4()), "base_plan_version": current}
        payload = validate_payload(payload, settings_service.timezone(conn))
        now = timeutil.now_utc_str()
        result = _dry_run(conn, payload)
        conn.execute(
            "INSERT INTO proposals(id, status, source, payload_json, payload_sha256, base_plan_version, summary, "
            "created_at, updated_at, rebased_from, last_preview_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                payload["proposal_id"],
                "pending",
                "ui",
                canonical_json(payload),
                payload_sha256(payload),
                current,
                payload["summary"],
                now,
                now,
                row["id"],
                result.model_dump_json(),
            ),
        )
        audit.log(
            conn,
            "proposal",
            payload["proposal_id"],
            "rebase",
            principal.actor,
            after={"rebased_from": row["id"], "base_plan_version": current},
            note=payload["summary"][:200],
        )
        preview = _preview_from_result(payload, result, current, pending=True)
        created = _create_response(_row(conn, payload["proposal_id"]), idempotent=False, preview=preview)
        return {**created, "rebased_from": row["id"]}


# =========================================================================== list


def list_proposals(
    conn: sqlite3.Connection, status: str | None = None, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    """Newest first. `stale` marks pending proposals whose base version is behind the current plan."""
    if status is not None and status not in STATUSES:
        raise AppError(
            "validation_error",
            f"状态 {status!r} 不合法。",
            f"可选：{', '.join(STATUSES)}。",
            status=422,
        )
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    where, params = ("WHERE status = ?", (status,)) if status else ("", ())
    rows = conn.execute(
        f"SELECT * FROM proposals {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    current = planread.current_plan_version(conn)
    items = []
    for row in rows:
        info = _info(conn, row, with_payload=False)
        info["stale"] = row["status"] == "pending" and row["base_plan_version"] < current
        items.append(info)
    return {"items": items, "current_plan_version": current}


list = list_proposals  # noqa: A001 - the name fixed by ARCHITECTURE.md section 4; module code uses _LIST
