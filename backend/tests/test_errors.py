"""Uniform error JSON for AppError, validation errors, HTTP errors and unexpected exceptions."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from app.errors import AppError, error_body, install_error_handlers

SECRET_MARKER = "super-secret-value-12345"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2)
    count: int


@pytest.fixture
def mini() -> TestClient:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/app-error")
    def app_error():
        raise AppError(
            "time_conflict",
            "两个任务的时间重叠。",
            "请调整其中一个的时间。",
            status=409,
            details={"blocks": ["a", "b"]},
            headers={"X-Extra": "1"},
        )

    @app.get("/app-error-minimal")
    def app_error_minimal():
        raise AppError("oops", "出错了")

    @app.get("/http-error")
    def http_error():
        raise HTTPException(status_code=403, detail="custom detail")

    @app.get("/boom")
    def boom():
        raise RuntimeError(f"database exploded with {SECRET_MARKER}")

    @app.post("/body")
    def body(payload: Body):
        return payload

    @app.get("/typed")
    def typed(n: int):
        return {"n": n}

    return TestClient(app, raise_server_exceptions=False)


def assert_uniform(payload: dict) -> dict:
    assert set(payload) == {"error"}
    err = payload["error"]
    assert set(err) == {"code", "message", "hint", "details"}
    assert (
        isinstance(err["code"], str) and isinstance(err["message"], str) and isinstance(err["details"], dict)
    )
    return err


def test_error_body_shape():
    body = error_body("x", "消息", "提示", {"k": 1})
    assert body == {"error": {"code": "x", "message": "消息", "hint": "提示", "details": {"k": 1}}}
    assert error_body("x", "m")["error"]["hint"] is None and error_body("x", "m")["error"]["details"] == {}


def test_app_error_maps_to_status_and_uniform_body(mini):
    r = mini.get("/app-error")
    assert r.status_code == 409
    err = assert_uniform(r.json())
    assert err == {
        "code": "time_conflict",
        "message": "两个任务的时间重叠。",
        "hint": "请调整其中一个的时间。",
        "details": {"blocks": ["a", "b"]},
    }
    assert r.headers["x-extra"] == "1"


def test_app_error_defaults_to_400_without_hint(mini):
    r = mini.get("/app-error-minimal")
    assert r.status_code == 400
    assert assert_uniform(r.json())["hint"] is None


def test_request_validation_errors_are_422_validation_error_in_chinese(mini):
    r = mini.post("/body", json={"name": "x"})
    assert r.status_code == 422
    err = assert_uniform(r.json())
    assert err["code"] == "validation_error"
    assert "缺少必填字段" in err["message"] or "缺少必填字段" in " ".join(err["details"]["summary"])
    assert err["hint"]
    locs = [e["loc"] for e in err["details"]["errors"]]
    assert ["body", "count"] in locs and ["body", "name"] in locs
    assert all(set(e) == {"loc", "type", "msg"} for e in err["details"]["errors"])
    summary = " ".join(err["details"]["summary"])
    assert "name：文本太短" in summary and "count：缺少必填字段" in summary


def test_unknown_fields_are_reported_as_forbidden(mini):
    r = mini.post("/body", json={"name": "ok", "count": 1, "override": True})
    assert r.status_code == 422
    err = assert_uniform(r.json())
    assert "override" in " ".join(err["details"]["summary"]) and "不被允许" in " ".join(
        err["details"]["summary"]
    )


def test_validation_errors_never_echo_submitted_values(mini):
    r = mini.post("/body", json={"name": SECRET_MARKER, "count": SECRET_MARKER})
    assert r.status_code == 422
    assert SECRET_MARKER not in r.text


def test_invalid_json_and_query_type_errors(mini):
    r = mini.post("/body", content="{not json", headers={"content-type": "application/json"})
    assert r.status_code == 422 and assert_uniform(r.json())["code"] == "validation_error"
    r = mini.get("/typed", params={"n": "abc"})
    assert r.status_code == 422
    err = assert_uniform(r.json())
    assert err["details"]["errors"][0]["loc"] == ["query", "n"]
    assert "n：应为整数" in err["details"]["summary"][0]


def test_http_exceptions_use_the_same_shape(mini):
    r = mini.get("/nope")
    assert r.status_code == 404
    err = assert_uniform(r.json())
    assert err["code"] == "not_found" and err["message"] and err["hint"]
    r = mini.delete("/typed")
    assert r.status_code == 405 and assert_uniform(r.json())["code"] == "method_not_allowed"
    r = mini.get("/http-error")
    assert r.status_code == 403
    err = assert_uniform(r.json())
    assert err["code"] == "forbidden" and err["details"] == {"detail": "custom detail"}


def test_unexpected_exceptions_are_generic_500s_without_leaks(mini):
    r = mini.get("/boom")
    assert r.status_code == 500
    err = assert_uniform(r.json())
    assert err["code"] == "internal_error"
    assert SECRET_MARKER not in r.text and "Traceback" not in r.text and "RuntimeError" not in r.text
    assert "服务器内部错误" in err["message"]
    assert "boom" not in json.dumps(err)


def test_real_app_error_bodies_are_uniform(client, anon_client):
    r = client.get("/api/v1/does-not-exist")
    assert r.status_code == 404 and assert_uniform(r.json())["code"] == "not_found"
    r = client.post("/api/v1/health")
    assert r.status_code == 405 and assert_uniform(r.json())["code"] == "method_not_allowed"
    r = client.put("/api/v1/settings", json={"timezone": 5})
    assert r.status_code == 422 and assert_uniform(r.json())["code"] == "validation_error"
    r = anon_client.put("/api/v1/settings", json={})
    assert r.status_code == 403 and assert_uniform(r.json())["code"] == "origin_rejected"
