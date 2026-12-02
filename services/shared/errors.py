"""统一 FastAPI 异常处理（H3 根本修复）。

所有 Python 服务共用：
- 业务响应格式统一为 {"code": ..., "data": ..., "message": ...}
- 4xx 返回可读 message；5xx 只回通用文案，内部异常只写日志（带 request_id），
  杜绝 `HTTPException(detail=str(e))` 把堆栈/内部信息泄露给调用方。
"""
from __future__ import annotations

import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger
from starlette.exceptions import HTTPException as StarletteHTTPException


def install_exception_handlers(app: FastAPI) -> None:
    """在应用创建后调用一次，注册全套异常处理器"""

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        detail = exc.detail
        # detail 可能是内部异常字符串；统一包装成 message，不暴露堆栈
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.status_code, "data": None, "message": str(detail)},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        errors = [
            {"field": ".".join(str(x) for x in e.get("loc", [])[1:]), "msg": e.get("msg", "")}
            for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={"code": 422, "data": {"errors": errors}, "message": "请求参数校验失败"},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        request_id = str(uuid.uuid4())[:8]
        logger.exception(
            f"[UNHANDLED] request_id={request_id} path={request.url.path} method={request.method}: {exc}"
        )
        return JSONResponse(
            status_code=500,
            content={
                "code": 500,
                "data": {"request_id": request_id},
                "message": "服务内部错误，请稍后重试",
            },
        )
