"""The FastAPI app shared by all four services: health probes, request log, error handling."""

import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from http import HTTPStatus

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.utils import suppress_instrumentation

from shoplite.common.constants import HEALTH_PATHS, PROBLEM_JSON
from shoplite.common.errors import ProblemError
from shoplite.common.logging import get_logger
from shoplite.common.settings import ShopLiteSettings

ReadyCheck = Callable[[], Awaitable[bool]]
LifespanDeps = Callable[[FastAPI, ShopLiteSettings], AbstractAsyncContextManager[Mapping[str, ReadyCheck]]]

log = get_logger(__name__)
MS_PER_S = 1000


def _problem(status: int, title: str, detail: str) -> JSONResponse:
    body = {"type": "about:blank", "title": title, "status": status, "detail": detail}
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON)


async def _failing_checks(checks: Mapping[str, ReadyCheck]) -> list[str]:
    """Run the checks without leaving telemetry: probe traffic says nothing about how shoppers are served."""
    failing = []
    for name, check in checks.items():
        try:
            with suppress_instrumentation():
                healthy = await check()
        except Exception:
            log.debug("readiness_check_failed", check=name, exc_info=True)
            healthy = False
        if not healthy:
            failing.append(name)
    return failing


def _health_router() -> APIRouter:
    router = APIRouter()

    @router.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        failing = await _failing_checks(request.app.state.ready_checks)
        if failing:
            return JSONResponse({"status": "unavailable", "failing": failing}, HTTPStatus.SERVICE_UNAVAILABLE)
        return JSONResponse({"status": "ok", "failing": []})

    return router


def _install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ProblemError)
    async def problem_handler(_request: Request, exc: ProblemError) -> JSONResponse:
        log.warning("request_failed", status=exc.status, detail=exc.detail)
        return _problem(exc.status, exc.title, exc.detail)

    @app.exception_handler(Exception)
    async def unexpected_handler(_request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled_error", error=type(exc).__name__, exc_info=exc)
        return _problem(HTTPStatus.INTERNAL_SERVER_ERROR, "Internal error", "unexpected failure")

    @app.middleware("http")
    async def request_log(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        started = time.perf_counter()
        status = HTTPStatus.INTERNAL_SERVER_ERROR.value
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            if request.url.path not in HEALTH_PATHS:
                log.info(
                    "request",
                    method=request.method,
                    path=request.url.path,
                    status=status,
                    duration_ms=round((time.perf_counter() - started) * MS_PER_S, 1),
                )


def create_service_app(settings: ShopLiteSettings, router: APIRouter, lifespan_deps: LifespanDeps) -> FastAPI:
    """Build one service's app; `lifespan_deps` opens its dependencies and yields their readiness checks."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with lifespan_deps(app, settings) as checks:
            app.state.ready_checks = checks
            yield

    app = FastAPI(title=f"shoplite-{settings.service}", lifespan=lifespan)
    app.state.ready_checks = {}
    _install_handlers(app)
    app.include_router(_health_router())
    app.include_router(router)
    return app
