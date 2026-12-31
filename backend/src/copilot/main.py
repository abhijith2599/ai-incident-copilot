"""Application factory. Run with `python -m copilot` (uvicorn, `log_config=None`)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from copilot.common.http import register_http_layer
from copilot.core.config import Settings, get_settings
from copilot.core.constants import API_PREFIX
from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database, create_database, require_login
from copilot.core.logging import configure_logging, get_logger
from copilot.features.alerts import EventLogFactory, alerts_router
from copilot.features.health import health_router


def create_app(
    settings: Settings | None = None,
    *,
    database: Database | None = None,
    event_log: EventLogFactory | None = None,
) -> FastAPI:
    """Build the FastAPI app. Logging is configured first so nothing logs unredacted.

    Args:
        settings: Read from the environment if None.
        database: Made from the settings at start if None.
        event_log: Without it a notification of an alert is answered with 503.
    """
    settings = settings or get_settings()
    configure_logging(settings, "api")
    app = FastAPI(title="AI Incident Copilot", version="0.1.0", lifespan=_lifespan)
    app.state.settings, app.state.database, app.state.event_log = settings, database, event_log
    register_http_layer(app)
    app.include_router(health_router, prefix=API_PREFIX)
    app.include_router(alerts_router, prefix=API_PREFIX)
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
        yield
    finally:
        if given is None:
            await database.close()
