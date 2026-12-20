"""Payments app factory."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.db import pool_is_up, postgres_pool
from shoplite.common.http import upstream_client
from shoplite.common.settings import ShopLiteSettings, get_settings, require
from shoplite.payments.repository import PgPaymentRepository
from shoplite.payments.router import PaymentsDeps, router


@asynccontextmanager
async def _dependencies(app: FastAPI, settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
    inventory_url = require(settings.inventory_url, "INVENTORY_URL")
    async with postgres_pool(settings) as pool, upstream_client(settings) as client:
        repository = PgPaymentRepository(pool)
        await repository.ensure_schema()
        app.state.deps = PaymentsDeps(store=repository, client=client, inventory_url=inventory_url)
        yield {"postgres": lambda: pool_is_up(pool)}


def create_app() -> FastAPI:
    """Build the payments app (uvicorn `--factory` entry point)."""
    return create_service_app(get_settings(), router, _dependencies)
