"""Connection helpers for Postgres and Redis, opened and closed with the app's lifespan."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
from redis.asyncio import Redis

from shoplite.common.cache import RedisCache
from shoplite.common.constants import DB_POOL_MIN
from shoplite.common.settings import ShopLiteSettings, require


@asynccontextmanager
async def postgres_pool(settings: ShopLiteSettings) -> AsyncIterator[asyncpg.Pool]:
    """Yield a connection pool for DATABASE_URL."""
    pool = await asyncpg.create_pool(
        require(settings.database_url, "DATABASE_URL"), min_size=DB_POOL_MIN, max_size=settings.db_pool_max
    )
    try:
        yield pool
    finally:
        await pool.close()


@asynccontextmanager
async def redis_cache(settings: ShopLiteSettings) -> AsyncIterator[RedisCache]:
    """Yield a cache for REDIS_URL."""
    redis = Redis.from_url(
        require(settings.redis_url, "REDIS_URL"),
        decode_responses=True,
        socket_timeout=settings.http_timeout_s,
        socket_connect_timeout=settings.http_timeout_s,
    )
    try:
        yield RedisCache(redis)
    finally:
        await redis.aclose()


async def pool_is_up(pool: asyncpg.Pool) -> bool:
    """Readiness check: one trivial query succeeds."""
    return bool(await pool.fetchval("SELECT 1") == 1)
