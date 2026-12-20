"""Inventory app factory."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.db import pool_is_up, postgres_pool, redis_cache
from shoplite.common.settings import ShopLiteSettings, get_settings
from shoplite.inventory.repository import PgStockRepository
from shoplite.inventory.router import InventoryDeps, router


@asynccontextmanager
async def _dependencies(app: FastAPI, settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
    async with postgres_pool(settings) as pool, redis_cache(settings) as cache:
        repository = PgStockRepository(pool)
        await repository.ensure_schema()
        app.state.deps = InventoryDeps(store=repository, cache=cache)
        yield {"postgres": lambda: pool_is_up(pool), "redis": cache.ping}


def create_app() -> FastAPI:
    """Build the inventory app (uvicorn `--factory` entry point)."""
    return create_service_app(get_settings(), router, _dependencies)
