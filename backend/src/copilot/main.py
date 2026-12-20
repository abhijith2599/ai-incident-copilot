"""Application factory. Run with `python -m copilot` (uvicorn, `log_config=None`)."""

from fastapi import FastAPI

from copilot.common.http import register_http_layer
from copilot.core.config import Settings, get_settings
from copilot.core.constants import API_PREFIX
from copilot.core.logging import configure_logging, get_logger
from copilot.features.health import health_router


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI app. Logging is configured first so nothing logs unredacted."""
    settings = settings or get_settings()
    configure_logging(settings, "api")
    app = FastAPI(title="AI Incident Copilot", version="0.1.0")
    register_http_layer(app)
    app.include_router(health_router, prefix=API_PREFIX)
    get_logger(__name__).info("app_created", mode=settings.mode.value)
    return app
