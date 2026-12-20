"""Liveness and readiness checks. Failures are logged by exception type only: errors can carry the DSN."""

import asyncio
from collections.abc import Awaitable, Callable

from redis.asyncio import from_url as redis_from_url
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


async def check_redis(url: str) -> bool:
    """Return True when Redis answers `PING` within the timeout."""
    client = redis_from_url(
        url, socket_connect_timeout=CHECK_TIMEOUT_SECONDS, socket_timeout=CHECK_TIMEOUT_SECONDS
    )
    try:
        await client.ping()
    except Exception as exc:  # any failure means "down"; only the type is logged
        log.warning("health_check_failed", component="redis", error_type=type(exc).__name__)
        return False
    finally:
        await client.aclose()
    return True


async def get_readiness(db: HealthCheck, redis: HealthCheck) -> ReadinessResponse:
    """Run both checks concurrently and report each component."""
    db_ok, redis_ok = await asyncio.gather(db(), redis())
    return ReadinessResponse(db="ok" if db_ok else "down", redis="ok" if redis_ok else "down")
