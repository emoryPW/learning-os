"""Service-level guarantees: principal checks inside the service, concurrency, DST, the scope matrix of /ai/*."""

from __future__ import annotations

import threading

import pytest
from plan_helpers import add_op, init_default_plan, update_op
from test_ai_support import NOW, PLAN_START, bid, build_scenario, fingerprint, make_proposal, proposal_count

from app.db import connect
from app.errors import AppError
from app.security import Principal
from app.services import plan as plan_service
from app.services import planread, proposals

BROWSER = Principal("browser")
TOKEN = Principal("token")
SOME_ID = "3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14"


@pytest.fixture
def scenario(conn, freeze):
    freeze(NOW)
    build_scenario(conn)
    return conn


def evening(date="2026-10-13", title="AI 加练"):
    return add_op(date, "20:00", "20:30", title, "coding", "补练习")


# =========================================================================== the service asserts the principal itself


@pytest.mark.parametrize("action", ["apply", "reject", "rebase"])
def test_the_service_refuses_a_token_principal_even_if_a_router_forgot_to(scenario, action):
    body = make_proposal(1, [evening()])
    proposals.create(scenario, body, "api", TOKEN)
    before = fingerprint(scenario)
    args = (
        (scenario, body["proposal_id"], [], TOKEN)
        if action == "apply"
        else (scenario, body["proposal_id"], TOKEN)
    )
    with pytest.raises(AppError) as info:
        getattr(proposals, action)(*args)
    assert info.value.code == "token_scope" and info.value.status == 403
    assert fingerprint(scenario) == before and planread.current_plan_version(scenario) == 1


def test_an_already_applied_proposal_is_not_revealed_to_a_token_either(scenario):
    body = make_proposal(1, [evening()])
    proposals.create(scenario, body, "api", TOKEN)
    proposals.apply(scenario, body["proposal_id"], [], BROWSER)
    with pytest.raises(AppError) as info:
        proposals.apply(scenario, body["proposal_id"], [], TOKEN)
    assert info.value.code == "token_scope"


def test_create_only_accepts_known_sources(scenario):
    with pytest.raises(ValueError):
        proposals.create(scenario, make_proposal(1, [evening()]), "email", TOKEN)


def test_module_exposes_the_documented_functions(scenario):
    for name in ("create", "get_with_preview", "apply", "reject", "rebase", "list"):
        assert callable(getattr(proposals, name)), name
    body = make_proposal(1, [evening()])
    proposals.create(scenario, body, "cli", TOKEN)
    listed = proposals.list(scenario)
    assert [item["id"] for item in listed["items"]] == [body["proposal_id"]]
    assert isinstance([1, 2], list), "the builtin list must still work next to the exported `list`"


def test_create_accepts_bytes_text_and_dicts(scenario):
    import json

    body = make_proposal(1, [evening()])
    text = json.dumps(body, ensure_ascii=False)
    first = proposals.create(scenario, text.encode("utf-8"), "api", TOKEN)
    second = proposals.create(scenario, text, "api", TOKEN)
    third = proposals.create(scenario, body, "api", TOKEN)
    assert [first["idempotent"], second["idempotent"], third["idempotent"]] == [False, True, True]
    assert proposal_count(scenario) == 1


def test_parse_proposal_is_pure(scenario):
    before = fingerprint(scenario, ("proposals", "audit_log", "plan_versions"))
    payload = proposals.parse_proposal(make_proposal(1, [evening()]), "America/Chicago")
    assert payload["operations"][0]["op"] == "add_block"
    assert "allowed_range" in payload
    assert proposals.payload_sha256(payload) == proposals.payload_sha256(
        dict(reversed(list(payload.items())))
    )
    with pytest.raises(AppError):
        proposals.parse_proposal({"nope": 1})
    assert fingerprint(scenario, ("proposals", "audit_log", "plan_versions")) == before


# =========================================================================== concurrency


def run_threads(cfg, target, count=2):
    results: list = [None] * count
    barrier = threading.Barrier(count)

    def worker(index: int) -> None:
        conn = connect(cfg.db_path)
        try:
            barrier.wait(timeout=10)
            try:
                results[index] = target(conn)
            except Exception as exc:  # noqa: BLE001 - the test inspects what each thread got
                results[index] = exc
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_simultaneous_identical_submissions_create_one_proposal(scenario, cfg):
    body = make_proposal(1, [evening()])
    results = run_threads(cfg, lambda c: proposals.create(c, body, "api", TOKEN), count=4)
    assert all(isinstance(r, dict) for r in results), results
    assert sorted(r["idempotent"] for r in results) == [False, True, True, True]
    assert proposal_count(scenario) == 1


def test_simultaneous_applies_change_the_plan_exactly_once(scenario, cfg):
    body = make_proposal(1, [evening(), update_op(bid("2026-10-13", "tue-B"), title="换", reason="r")])
    proposals.create(scenario, body, "api", TOKEN)
    results = run_threads(cfg, lambda c: proposals.apply(c, body["proposal_id"], [], BROWSER), count=4)
    assert all(isinstance(r, dict) for r in results), results
    assert sorted(r["idempotent"] for r in results) == [False, True, True, True]
    assert planread.current_plan_version(scenario) == 2
    assert [
        b["title"]
        for b in planread.list_blocks(scenario, "2026-10-13", "2026-10-13")
        if b["title"] == "AI 加练"
    ] == ["AI 加练"]


def test_two_different_proposals_on_the_same_version_cannot_both_apply(scenario, cfg):
    first = make_proposal(1, [evening(title="甲")])
    second = make_proposal(1, [evening("2026-10-15", "乙")])
    proposals.create(scenario, first, "api", TOKEN)
    proposals.create(scenario, second, "api", TOKEN)
    targets = [first["proposal_id"], second["proposal_id"]]
    results = run_threads(cfg, lambda c: proposals.apply(c, targets.pop(), [], BROWSER), count=2)
    won = [r for r in results if isinstance(r, dict)]
    lost = [r for r in results if isinstance(r, AppError)]
    assert len(won) == 1 and len(lost) == 1 and lost[0].code == "stale_plan_version"
    assert planread.current_plan_version(scenario) == 2


# =========================================================================== DST: proposals cannot guess wall-clock times


def test_a_time_that_does_not_exist_is_reported_not_guessed(conn, freeze):
    freeze("2027-03-07T18:00:00Z")
    init_default_plan(conn, "2027-03-08")
    body = make_proposal(
        1,
        [add_op("2027-03-14", "02:30", "03:30", "春季switch", "coding")],
        allowed=("2027-03-08", "2027-03-21"),
    )
    created = proposals.create(conn, body, "api", TOKEN)
    assert created["validity"] == "invalid"
    assert "nonexistent_local_time" in [e["code"] for e in created["preview"]["errors"]]
    assert planread.current_plan_version(conn) == 1


def test_an_ambiguous_time_is_reported_not_guessed(conn, freeze):
    freeze("2027-10-31T18:00:00Z")
    init_default_plan(conn, "2027-11-01")
    body = make_proposal(
        1,
        [add_op("2027-11-07", "01:30", "02:30", "秋季重复的一小时", "coding")],
        allowed=("2027-11-01", "2027-11-14"),
    )
    created = proposals.create(conn, body, "api", TOKEN)
    assert created["validity"] == "invalid"
    assert "ambiguous_local_time" in [e["code"] for e in created["preview"]["errors"]]


def test_a_normal_day_after_a_dst_change_works(conn, freeze):
    freeze("2027-03-14T18:00:00Z")  # the day itself is 23 hours long
    init_default_plan(conn, "2027-03-15")
    body = make_proposal(
        1,
        [add_op("2027-03-16", "20:00", "20:30", "夏令时之后", "coding")],
        allowed=("2027-03-15", "2027-03-28"),
    )
    created = proposals.create(conn, body, "api", TOKEN)
    assert created["validity"] == "valid"
    assert plan_service is not None


# =========================================================================== scope matrix


ENDPOINTS = [
    ("GET", "/context", None),
    ("POST", "/context/export", {}),
    ("GET", "/schema/proposal", None),
    ("GET", "/schema/context", None),
    ("GET", "/prompt", None),
    ("GET", "/proposals", None),
    ("GET", f"/proposals/{SOME_ID}", None),
    ("POST", "/proposals", "proposal"),
    ("POST", f"/proposals/{SOME_ID}/apply", {"confirm": True}),
    ("POST", f"/proposals/{SOME_ID}/reject", None),
    ("POST", f"/proposals/{SOME_ID}/rebase", None),
]
# scope of each endpoint: R (browser or token), B (browser only), P (browser or token)
SCOPES = {
    "/context": "R",
    "/context/export": "B",
    "/schema/proposal": "R",
    "/schema/context": "R",
    "/prompt": "R",
    "/proposals": "R",
    f"/proposals/{SOME_ID}": "R",
    f"/proposals/{SOME_ID}/apply": "B",
    f"/proposals/{SOME_ID}/reject": "B",
    f"/proposals/{SOME_ID}/rebase": "B",
}


@pytest.fixture
def started(client, freeze):
    freeze(NOW)
    assert client.post("/api/v1/plan/init", json={"start_date": PLAN_START}).status_code == 200
    return client


def call(http, method, path, body):
    url = f"/api/v1/ai{path}"
    if body == "proposal":
        body = make_proposal(1, [evening()])
    return http.request(method, url, json=body) if body is not None else http.request(method, url)


@pytest.mark.parametrize("method, path, body", ENDPOINTS)
def test_scope_matrix(started, token_client, anon_client, method, path, body):
    scope = "P" if (method, path) == ("POST", "/proposals") else SCOPES[path]
    anon = call(anon_client, method, path, body)
    assert anon.status_code in (401, 403), (method, path, anon.status_code)
    assert anon.json()["error"]["code"] in ("login_required", "origin_rejected")
    token = call(token_client, method, path, body)
    if scope == "B":
        assert token.status_code == 403 and token.json()["error"]["code"] == "token_scope", (method, path)
    else:
        assert token.status_code in (200, 201, 404), (
            method,
            path,
            token.status_code,
            token.text,
        )  # 404 = auth passed, no such proposal
    browser = call(started, method, path, body)
    assert browser.status_code != 403 and browser.status_code != 401, (method, path, browser.text)


def test_a_foreign_origin_cannot_use_the_browser_endpoints(started, conn):
    body = make_proposal(1, [evening()])
    assert started.post("/api/v1/ai/proposals", json=body).status_code == 201
    hostile = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    for action, payload in (("apply", {"confirm": True}), ("reject", None), ("rebase", None)):
        response = started.post(
            f"/api/v1/ai/proposals/{body['proposal_id']}/{action}", json=payload, headers=hostile
        )
        assert response.status_code == 403, action
    assert (
        started.post("/api/v1/ai/proposals", json=make_proposal(1, [evening()]), headers=hostile).status_code
        == 403
    )
    assert planread.current_plan_version(conn) == 1
    assert proposal_count(conn) == 1
