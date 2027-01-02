"""Application factory. Run with `python -m copilot` (uvicorn, `log_config=None`)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.routing import APIRoute

from copilot.common.body_limit import BodyLimit
from copilot.common.http import register_http_layer
from copilot.common.openapi import use_problem_media_type
from copilot.common.origin_guard import OriginGuard
from copilot.core.config import Settings, get_settings
from copilot.core.constants import API_PREFIX
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, require_login
from copilot.core.logging import configure_logging, get_logger
from copilot.engine.incidents.queue import PostgresJobQueue
from copilot.engine.incidents.signals import EventSignals
from copilot.features.access import setup_access
from copilot.features.actions import actions_router
from copilot.features.alerts import alerts_router
from copilot.features.health import health_router
from copilot.features.incidents import JobQueueFactory, incidents_router

_ROUTERS = (health_router, alerts_router, incidents_router, actions_router)


def _operation_id(route: APIRoute) -> str:
    return "_".join([*map(str, route.tags[:1]), route.name])


def create_app(
    settings: Settings | None = None,
    *,
    database: Database | None = None,
    job_queue: JobQueueFactory = PostgresJobQueue,
) -> FastAPI:
    """Build the FastAPI app. Logging is configured first so nothing logs unredacted.

    Args:
        settings: Read from the environment if None.
        database: Made from the settings at start if None.
        job_queue: Where requests of runs go; tests put things in its way.
    """
    settings = settings or get_settings()
    configure_logging(settings, "api")
    app = FastAPI(
        title="AI Incident Copilot",
        version="0.1.0",
        lifespan=_lifespan,
        # Their pages load scripts from elsewhere into the origin that tokens are used on.
        docs_url=None,
        redoc_url=None,
        generate_unique_id_function=_operation_id,
    )
    app.state.settings, app.state.database, app.state.job_queue = settings, database, job_queue
    setup_access(app)
    # These two are added first, so they run inside the middleware that gives a request its id and logs it.
    app.add_middleware(BodyLimit)
    app.add_middleware(OriginGuard, hosts=settings.api_allowed_hosts, origins=settings.api_allowed_origins)
    register_http_layer(app)
    for router in _ROUTERS:
        app.include_router(router, prefix=API_PREFIX)
    use_problem_media_type(app)
    get_logger(__name__).info("app_created", mode=settings.mode.value)
    return app


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    given: Database | None = app.state.database
    database = given or create_database(settings)
    app.state.database = database
    try:
        await require_login(database, DatabaseLogin.API, allow_owner=settings.dev_allow_database_owner)
        dsn = database.engine.url.set(drivername="postgresql")
        signals = EventSignals(dsn.render_as_string(hide_password=False))
        app.state.event_signals = signals
        signals.start()
        try:
            yield
        finally:
            await signals.close()
    finally:
        if given is None:
            await database.close()
