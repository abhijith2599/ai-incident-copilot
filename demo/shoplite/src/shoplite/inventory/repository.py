"""Postgres access for inventory: the stock table is the source of truth."""

from typing import Protocol

import asyncpg

from shoplite.common.constants import SEED_PRODUCTS, SEED_QUANTITY
from shoplite.common.db import connection
from shoplite.common.schemas import StockItem

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock (
    sku TEXT PRIMARY KEY, name TEXT NOT NULL, price NUMERIC(12, 2) NOT NULL, quantity INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reservations (
    reservation_id TEXT PRIMARY KEY, sku TEXT NOT NULL, quantity INTEGER NOT NULL,
    order_id TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
SEED = "INSERT INTO stock (sku, name, price, quantity) VALUES ($1, $2, $3, $4) ON CONFLICT (sku) DO NOTHING"
SELECT_STOCK = "SELECT sku, name, price, quantity AS available FROM stock WHERE sku = $1"
DECREMENT = "UPDATE stock SET quantity = quantity - $2 WHERE sku = $1 AND quantity >= $2"
INSERT_RESERVATION = (
    "INSERT INTO reservations (reservation_id, sku, quantity, order_id) VALUES ($1, $2, $3, $4)"
)


class StockStore(Protocol):
    """What the inventory service needs from storage."""

    async def get_stock(self, sku: str) -> StockItem | None:
        """Return the product or None."""
        ...

    async def reserve(self, reservation_id: str, sku: str, quantity: int, order_id: str) -> bool:
        """Take stock atomically; False when there is not enough."""
        ...


class PgStockRepository:
    """`StockStore` on an asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Use an existing pool."""
        self._pool = pool

    async def ensure_schema(self) -> None:
        """Create the tables and seed the products; safe to run on every start."""
        async with connection(self._pool) as conn:
            await conn.execute(SCHEMA)
            await conn.executemany(
                SEED, [(sku, name, price, SEED_QUANTITY) for sku, name, price in SEED_PRODUCTS]
            )

    async def get_stock(self, sku: str) -> StockItem | None:
        """Return the product or None."""
        async with connection(self._pool) as conn:
            row = await conn.fetchrow(SELECT_STOCK, sku)
        return StockItem(**dict(row)) if row else None

    async def reserve(self, reservation_id: str, sku: str, quantity: int, order_id: str) -> bool:
        """Decrement stock and record the reservation in one transaction."""
        async with connection(self._pool) as conn, conn.transaction():
            updated = await conn.execute(DECREMENT, sku, quantity)
            if updated != "UPDATE 1":
                return False
            await conn.execute(INSERT_RESERVATION, reservation_id, sku, quantity, order_id)
            return True
