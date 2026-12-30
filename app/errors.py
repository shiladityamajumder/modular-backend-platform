"""Every error leaves the API in one format: RFC 9457 problem details."""

from http import HTTPStatus
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException

logger = structlog.get_logger(__name__)


# How the API documentation describes errors.
PROBLEM_RESPONSE: dict[str, Any] = {
    "description": "What went wrong, as RFC 9457 problem details",
    "content": {
        "application/problem+json": {
            "schema": {
                "type": "object",
                "required": ["title", "status", "code", "detail"],
                "properties": {
                    "title": {"type": "string"},
                    "status": {"type": "integer"},
                    "code": {"type": "string", "description": "Stable, for use in programs"},
                    "detail": {"type": "string", "description": "For people"},
                    "errors": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "field": {"type": "string"},
                                "message": {"type": "string"},
                            },
                        },
                    },
                },
            }
        }
    },
}


class Problem(Exception):  # noqa: N818 - named after the standard
    """An expected failure. `code` is stable, so clients can act on it."""

    def __init__(self, status: int, code: str, detail: str, **headers: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.headers = headers


def not_found(what: str) -> Problem:
    return Problem(404, "not_found", f"{what} not found.")


def _response(
    status: int, code: str, detail: str, headers: dict[str, str] | None = None, **extra: Any
) -> JSONResponse:
    body = {"title": HTTPStatus(status).phrase, "status": status, "code": code, "detail": detail}
    return JSONResponse({**body, **extra}, status, headers, media_type="application/problem+json")


async def _problem(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, Problem)
    return _response(exc.status, exc.code, exc.detail, exc.headers)


async def _http(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    code = HTTPStatus(exc.status_code).name.lower()
    return _response(exc.status_code, code, str(exc.detail), dict(exc.headers or {}))


async def _validation(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # Leaves out the rejected values: they may be private, and they end up in logs.
    errors = [
        {"field": ".".join(map(str, error["loc"][1:])), "message": error["msg"]}
        for error in exc.errors()
    ]
    return _response(422, "invalid", "Some values are not valid.", errors=errors)


# Deadlock, serialization failure and lock timeout. Then: shutting down, crashed, starting.
_TRY_AGAIN = {"40P01", "40001", "55P03", "57P01", "57P02", "57P03"}


def _is_temporary(exc: DBAPIError) -> bool:
    code = getattr(exc.orig, "sqlstate", None) or ""
    # Codes with 08 are connection problems, also while a connection is only being opened.
    return exc.connection_invalidated or code in _TRY_AGAIN or code.startswith("08")


async def _database(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, DBAPIError) and not _is_temporary(exc):
        raise exc
    logger.error("database_unavailable", exc_info=exc)
    return _response(503, "unavailable", "Try again in a moment.", {"Retry-After": "2"})


async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
    return _response(500, "server_error", "Something went wrong on our side.")


def add_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(Problem, _problem)
    app.add_exception_handler(HTTPException, _http)
    app.add_exception_handler(RequestValidationError, _validation)
    for unavailable in (DBAPIError, PoolTimeout, OSError):
        app.add_exception_handler(unavailable, _database)
    app.add_exception_handler(Exception, _unexpected)
