import asyncio
from typing import Any

import asyncpg
import pytest

from shoplite.common import db
from shoplite.common.constants import DEFAULT_DB_POOL_MAX, ServiceName
from shoplite.common.db import postgres_pool
from shoplite.common.settings import ShopLiteSettings


class FakePool:
    async def close(self) -> None:
        """Nothing to close."""


@pytest.mark.parametrize("pool_max", [1, DEFAULT_DB_POOL_MAX])
async def test_pool_minimum_never_exceeds_the_maximum(pool_max: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """asyncpg's default minimum is 10; with a smaller maximum it refuses to start."""
    sizes: dict[str, Any] = {}

    async def create_pool(_dsn: str, **options: Any) -> FakePool:
        sizes.update(options)
        return FakePool()

    monkeypatch.setattr(asyncpg, "create_pool", create_pool)
    settings = ShopLiteSettings(
        service=ServiceName.PAYMENTS, database_url="postgresql://db/shoplite", db_pool_max=pool_max
    )
    async with postgres_pool(settings):
        pass
    assert sizes["max_size"] == pool_max
    assert 0 < sizes["min_size"] <= pool_max


async def test_a_connection_that_never_comes_back_does_not_hold_up_the_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class LeakingPool(FakePool):
        async def close(self) -> None:
            await asyncio.Event().wait()

    async def create_pool(_dsn: str, **_options: Any) -> FakePool:
        return LeakingPool()

    monkeypatch.setattr(asyncpg, "create_pool", create_pool)
    monkeypatch.setattr(db, "POOL_CLOSE_TIMEOUT_S", 0.01)
    settings = ShopLiteSettings(service=ServiceName.PAYMENTS, database_url="postgresql://db/shoplite")
    async with asyncio.timeout(5):
        async with postgres_pool(settings):
            pass
