"""Every use of the database pool waits for a limited time, and running out ends the request."""

import json
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from pydantic import SecretStr

from shoplite.common.app import ReadyCheck, create_service_app
from shoplite.common.constants import ServiceName
from shoplite.common.db import connection, pool_is_up
from shoplite.common.logging import configure_logging
from shoplite.common.settings import ShopLiteSettings
from shoplite.inventory.repository import PgStockRepository
from shoplite.orders.repository import PgOrderRepository
from shoplite.orders.schemas import Order
from shoplite.payments.repository import PgPaymentRepository

SOURCE = Path(__file__).resolve().parents[3] / "src" / "shoplite"


class FakeConnection:
    async def execute(self, *_args: object) -> str:
        return "UPDATE 1"

    async def executemany(self, *_args: object) -> None:
        """Seeding."""

    async def fetchrow(self, *_args: object) -> None:
        return None

    async def fetchval(self, *_args: object) -> int:
        return 1

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield


class FakePool:
    """Offers only what the one helper uses, so any other use of a pool fails."""

    def __init__(self, *, is_exhausted: bool = False) -> None:
        self.is_exhausted = is_exhausted
        self.waits: list[float] = []
        self.out = 0

    async def acquire(self, *, timeout: float) -> FakeConnection:  # noqa: ASYNC109 - asyncpg
        self.waits.append(timeout)
        if self.is_exhausted:
            raise TimeoutError
        self.out += 1
        return FakeConnection()

    async def release(self, _connection: FakeConnection, *, timeout: float) -> None:  # noqa: ASYNC109
        assert timeout > self.waits[-1]
        self.out -= 1


async def test_every_repository_borrows_and_returns_with_the_same_limit() -> None:
    pool: Any = FakePool()
    payments, orders, stock = PgPaymentRepository(pool), PgOrderRepository(pool), PgStockRepository(pool)
    await payments.ensure_schema()
    await payments.claim("p1", "o1", "SKU-001", 1)
    await payments.get_by_order("o1")
    await payments.release("o1")
    with pytest.raises(RuntimeError):  # the fake holds no rows
        await payments.mark_charged("o1", Decimal("1.00"))
    await orders.ensure_schema()
    order = Order(order_id="o1", status="x", sku="s", quantity=1, customer_id="c", total=Decimal(1))
    await orders.save(order)
    await orders.get("o1")
    await stock.ensure_schema()
    await stock.get_stock("SKU-001")
    await stock.reserve("r1", "SKU-001", 1, "o1")
    assert await pool_is_up(pool)
    assert set(pool.waits) == {0.5}
    assert pool.out == 0


async def test_a_connection_comes_back_after_a_failure() -> None:
    pool: Any = FakePool()
    with pytest.raises(ValueError, match="boom"):
        async with connection(pool):
            raise ValueError("boom")
    assert pool.out == 0


def test_no_code_uses_a_pool_past_the_helper() -> None:
    direct = re.compile(r"pool\.(acquire|release|execute|executemany|fetch\w*)\(")
    users = {p.relative_to(SOURCE).as_posix() for p in SOURCE.rglob("*.py") if direct.search(p.read_text())}
    assert users == {"common/db.py"}


@asynccontextmanager
async def _no_deps(_app: FastAPI, _settings: ShopLiteSettings) -> AsyncIterator[Mapping[str, ReadyCheck]]:
    yield {}


async def test_an_exhausted_pool_ends_the_request_and_names_our_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("payments")
    pool: Any = FakePool(is_exhausted=True)
    router = APIRouter()

    @router.get("/pay")
    async def pay() -> None:
        await PgPaymentRepository(pool).claim("p1", "o1", "SKU-001", 1)

    settings = ShopLiteSettings(service=ServiceName.ORDERS, order_id_secret=SecretStr("x"))
    app = create_service_app(settings, router, _no_deps)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/pay")
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    (failure,) = [line for line in lines if line["message"] == "unhandled_error"]
    assert (response.status_code, failure["error"]) == (500, "TimeoutError")
    assert "repository.py" in failure["exception"]
    assert "in claim" in failure["exception"]
