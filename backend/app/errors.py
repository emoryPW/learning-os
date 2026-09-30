"""Uniform error model: every non-2xx body is {"error": {code, message, hint, details}} with zh-CN text."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    """A business or protocol error with a stable machine code and zh-CN explanation."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str | None = None,
        status: int = 400,
        details: dict[str, Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.status = status
        self.details = details or {}
        self.headers = headers


def error_body(
    code: str, message: str, hint: str | None = None, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {"code": code, "message": message, "hint": hint, "details": jsonable_encoder(details or {})}
    }


def error_response(
    status: int,
    code: str,
    message: str,
    hint: str | None = None,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(error_body(code, message, hint, details), status_code=status, headers=headers)


_HTTP_CODES = {
    400: ("bad_request", "请求无法处理", "请检查请求内容后重试。"),
    401: ("unauthorized", "需要有效的身份凭据", "请使用应用界面，或携带有效的 API token。"),
    403: ("forbidden", "没有权限执行该操作", "请从应用界面操作，或检查 API token 的权限范围。"),
    404: ("not_found", "找不到请求的资源", "请检查地址是否正确；如果是页面，请返回首页重试。"),
    405: ("method_not_allowed", "该地址不支持当前请求方法", "请查看 /api/docs 中该接口允许的方法。"),
    409: ("conflict", "请求与当前状态冲突", "请刷新数据后重试。"),
    413: ("payload_too_large", "请求内容过大", "请缩小内容后重试。"),
    415: ("unsupported_media_type", "不支持的内容类型", "请使用 application/json。"),
}

_VALIDATION_ZH = {
    "missing": "缺少必填字段",
    "extra_forbidden": "包含不被允许的字段（未知字段会被拒绝）",
    "string_type": "应为文本",
    "int_type": "应为整数",
    "int_parsing": "应为整数",
    "int_from_float": "应为整数",
    "float_type": "应为数字",
    "float_parsing": "应为数字",
    "finite_number": "应为有限的数字",
    "bool_type": "应为布尔值（true/false）",
    "bool_parsing": "应为布尔值（true/false）",
    "string_too_short": "文本太短",
    "string_too_long": "文本太长",
    "string_pattern_mismatch": "格式不正确",
    "greater_than": "数值太小",
    "greater_than_equal": "数值太小",
    "less_than": "数值太大",
    "less_than_equal": "数值太大",
    "literal_error": "取值不在允许的范围内",
    "enum": "取值不在允许的范围内",
    "json_invalid": "不是合法的 JSON",
    "model_type": "应为对象",
    "dict_type": "应为对象",
    "list_type": "应为数组",
    "too_short": "数量太少",
    "too_long": "数量太多",
    "date_type": "应为日期",
    "date_parsing": "日期格式应为 YYYY-MM-DD",
    "datetime_type": "应为日期时间",
    "datetime_parsing": "日期时间格式不正确",
    "union_tag_invalid": "类型标识不在允许的范围内",
    "union_tag_not_found": "缺少类型标识",
    "url_parsing": "不是合法的链接",
    "uuid_parsing": "不是合法的 UUID",
}

_LOC_PREFIXES = {"body", "query", "path", "header", "cookie"}


def _describe_validation_error(err: dict[str, Any]) -> str:
    loc = list(err.get("loc", ()))
    if loc and loc[0] in _LOC_PREFIXES:
        loc = loc[1:]
    where = ".".join(str(p) for p in loc)
    etype = err.get("type", "")
    if etype in ("value_error", "assertion_error"):
        text = str(err.get("msg", "")).removeprefix("Value error, ").removeprefix("Assertion failed, ")
    else:
        text = _VALIDATION_ZH.get(etype) or str(err.get("msg", "值不合法"))
    return f"{where}：{text}" if where else text


def validation_error_response(exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    items = [
        {"loc": list(e.get("loc", ())), "type": e.get("type", ""), "msg": str(e.get("msg", ""))}
        for e in errors
    ]
    lines = [_describe_validation_error(e) for e in errors]
    first = lines[0] if lines else "请求内容不合法"
    message = (
        f"请求内容有误：{first}" if len(lines) <= 1 else f"请求内容有 {len(lines)} 处错误，首个：{first}"
    )
    return error_response(
        422,
        "validation_error",
        message,
        "请按提示修改对应字段后重试；完整的字段要求见 /api/docs。",
        {"errors": items, "summary": lines[:20]},
    )


async def _app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    return error_response(exc.status, exc.code, exc.message, exc.hint, exc.details, exc.headers)


async def _validation_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    return validation_error_response(exc)


async def _http_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code, message, hint = _HTTP_CODES.get(
        exc.status_code, ("http_error", f"请求未能完成（HTTP {exc.status_code}）", "请稍后重试。")
    )
    details: dict[str, Any] = {}
    default_phrase = ""
    try:
        default_phrase = HTTPStatus(exc.status_code).phrase
    except ValueError:
        pass
    if isinstance(exc.detail, str) and exc.detail and exc.detail != default_phrase:
        details["detail"] = exc.detail
    return error_response(
        exc.status_code, code, message, hint, details, dict(exc.headers) if exc.headers else None
    )


async def _unexpected_handler(_: Request, exc: Exception) -> JSONResponse:
    # Starlette calls this from ServerErrorMiddleware, which wraps every user middleware: the security headers
    # the middleware adds to other responses have to be set here. The body is generic on purpose (no details).
    return error_response(
        500,
        "internal_error",
        "服务器内部错误，本次操作未完成。",
        "请重试；如果问题持续，请查看运行应用的终端里的后端日志，或先导出备份再重启应用。",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unexpected_handler)
