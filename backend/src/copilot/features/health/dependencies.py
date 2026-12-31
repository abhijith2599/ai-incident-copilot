"""FastAPI dependencies for the health feature; tests override them to fake the infrastructure."""

from functools import partial
from typing import Annotated

from fastapi import Depends

from copilot.core.config import Settings, get_settings
from copilot.features.health.service import HealthCheck, check_db


def get_db_check(settings: Annotated[Settings, Depends(get_settings)]) -> HealthCheck:
    """Return the database check bound to the configured URL."""
    return partial(check_db, str(settings.database_url))
