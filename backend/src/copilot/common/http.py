"""HTTP plumbing shared by every feature: request-id logging middleware and problem+json error handlers."""

import re
import time
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import Scope

from copilot.core.constants import (
    MAX_REQUEST_ID_LENGTH,
    PROBLEM_JSON_MEDIA_TYPE,
    REQUEST_ID_HEADER,
    REQUEST_ID_PATTERN,
)
from copilot.core.errors import (
    AppError,
    ProblemDetail,
    RequestInvalidError,
    problem_for,
    problem_for_status,
    problem_for_unexpected,
)
from copilot.core.logging import bind_log_context, clear_log_context, get_logger

log = get_logger(__name__)
MS_PER_SECOND = 1000


def resolve_request_id(incoming: str | None, pattern: re.Pattern[str] = REQUEST_ID_PATTERN) -> str:
    """Keep a well-formed incoming id, otherwise generate one (the id ends up in logs and headers)."""
    if incoming and len(incoming) <= MAX_REQUEST_ID_LENGTH and pattern.fullmatch(incoming):
        return incoming
    return uuid4().hex


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Bind `request_id` to every log line of the request, echo it in the response, log the outcome."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Handle one request."""
        request_id = resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
        request.state.request_id = request_id
        clear_log_context()
        bind_log_context(request_id=request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            response.headers[REQUEST_ID_HEADER] = request_id
            log.info(
                "request_completed",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - started) * MS_PER_SECOND, 1),
            )
            return response
        finally:
            clear_log_context()


def _problem_response(problem: ProblemDetail, request: Request) -> JSONResponse:
    headers = {}
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(
        problem.model_dump(), status_code=problem.status, media_type=PROBLEM_JSON_MEDIA_TYPE, headers=headers
    )


def problem_response(error: AppError, scope: Scope) -> JSONResponse:
    """The answer of a middleware that refuses a request; the error handlers are further in."""
    request = Request(scope)
    log.warning("request_refused", code=error.code, path=request.url.path)
    return _problem_response(problem_for(error, request.url.path), request)


async def handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    """Render an expected `AppError` as problem+json."""
    if not isinstance(exc, AppError):
        raise exc
    response = _problem_response(problem_for(exc, request.url.path), request)
    response.headers.update(exc.headers)
    return response


async def handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    """Render the framework's own errors (unknown route, wrong method) as problem+json."""
    if not isinstance(exc, HTTPException):
        raise exc
    response = _problem_response(problem_for_status(exc.status_code, request.url.path), request)
    response.headers.update(exc.headers or {})  # e.g. Allow on a 405
    return response


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    """Render a schema validation failure as problem+json, naming fields but never echoing values."""
    if not isinstance(exc, RequestValidationError):
        raise exc
    problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['type']}" for e in exc.errors())
    return _problem_response(problem_for(RequestInvalidError(problems), request.url.path), request)


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Log an unexpected exception and answer a generic 500 problem+json that leaks nothing."""
    log.error("unhandled_exception", path=request.url.path, error=exc, exc_info=exc)
    return _problem_response(problem_for_unexpected(request.url.path), request)


def register_http_layer(app: FastAPI) -> None:
    """Install the middleware and error handlers on the app."""
    app.add_middleware(RequestContextMiddleware)
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(HTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
