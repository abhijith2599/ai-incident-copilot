"""Liveness and readiness checks. Failures are logged by exception type only: errors can carry the DSN."""

import asyncio
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from copilot.core.logging import get_logger
from copilot.features.health.constants import CHECK_TIMEOUT_SECONDS
from copilot.features.health.schemas import ReadinessResponse

log = get_logger(__name__)
HealthCheck = Callable[[], Awaitable[bool]]


async def check_db(url: str) -> bool:
    """Return True when Postgres answers `SELECT 1` within the timeout."""
    engine = create_async_engine(url, connect_args={"timeout": CHECK_TIMEOUT_SECONDS})
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception as exc:  # any failure means "down"; only the type is logged
        log.warning("health_check_failed", component="db", error_type=type(exc).__name__)
        return False
    finally:
        await engine.dispose()
    return True


async def get_readiness(db: HealthCheck) -> ReadinessResponse:
    """Run the checks and report each component."""
    return ReadinessResponse(db="ok" if await db() else "down")
