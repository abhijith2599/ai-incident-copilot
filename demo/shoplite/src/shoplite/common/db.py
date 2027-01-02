"""Connection helpers for Postgres and Redis, opened and closed with the app's lifespan."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import asyncpg
from redis.asyncio import Redis

from shoplite.common.cache import RedisCache
from shoplite.common.constants import (
    DB_POOL_MIN,
    POOL_ACQUIRE_TIMEOUT_S,
    POOL_CLOSE_TIMEOUT_S,
    POOL_RELEASE_TIMEOUT_S,
)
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
        # It waits for borrowed connections, and cuts them off when it is cancelled.
        with suppress(TimeoutError):
            await asyncio.wait_for(pool.close(), POOL_CLOSE_TIMEOUT_S)


@asynccontextmanager
async def connection(pool: asyncpg.Pool) -> AsyncIterator[asyncpg.Connection]:
    """Borrow a connection; every use of the pool goes through here.

    Raises:
        TimeoutError: none was free in time.
    """
    borrowed = await pool.acquire(timeout=POOL_ACQUIRE_TIMEOUT_S)
    try:
        yield borrowed
    finally:
        await pool.release(borrowed, timeout=POOL_RELEASE_TIMEOUT_S)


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
    async with connection(pool) as conn:
        return bool(await conn.fetchval("SELECT 1") == 1)
