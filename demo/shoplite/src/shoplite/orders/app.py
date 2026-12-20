"""Orders app factory."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.db import pool_is_up, postgres_pool, redis_cache
from shoplite.common.http import upstream_client
from shoplite.common.settings import ORDER_ID_SECRET_MISSING, ShopLiteSettings, get_settings, require
from shoplite.orders.deps import OrdersDeps
from shoplite.orders.repository import PgOrderRepository
from shoplite.orders.router import router


@asynccontextmanager
async def _dependencies(app: FastAPI, settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
    payments_url = require(settings.payments_url, "PAYMENTS_URL")
    order_id_secret = settings.order_id_secret
    if order_id_secret is None:  # the settings validator already guarantees this
        raise RuntimeError(ORDER_ID_SECRET_MISSING)
    async with (
        postgres_pool(settings) as pool,
        redis_cache(settings) as cache,
        upstream_client(settings) as client,
    ):
        repository = PgOrderRepository(pool)
        await repository.ensure_schema()
        app.state.deps = OrdersDeps(
            store=repository,
            cache=cache,
            client=client,
            payments_url=payments_url,
            order_id_secret=order_id_secret,
        )
        yield {"postgres": lambda: pool_is_up(pool), "redis": cache.ping}


def create_app() -> FastAPI:
    """Build the orders app (uvicorn `--factory` entry point)."""
    return create_service_app(get_settings(), router, _dependencies)
