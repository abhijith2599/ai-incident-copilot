"""Gateway app factory."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.http import upstream_client
from shoplite.common.settings import ShopLiteSettings, get_settings, require
from shoplite.gateway.router import GatewayDeps, router


@asynccontextmanager
async def _dependencies(app: FastAPI, settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
    orders_url = require(settings.orders_url, "ORDERS_URL")
    inventory_url = require(settings.inventory_url, "INVENTORY_URL")
    async with upstream_client(settings) as client:
        app.state.deps = GatewayDeps(client=client, orders_url=orders_url, inventory_url=inventory_url)
        yield {}


def create_app() -> FastAPI:
    """Build the gateway app (uvicorn `--factory` entry point)."""
    return create_service_app(get_settings(), router, _dependencies)
