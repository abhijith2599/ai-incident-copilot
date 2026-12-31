"""Postgres access for orders."""

from typing import Protocol

import asyncpg

from shoplite.common.db import connection
from shoplite.orders.schemas import Order

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, status TEXT NOT NULL, sku TEXT NOT NULL, quantity INTEGER NOT NULL,
    customer_id TEXT NOT NULL, total NUMERIC(12, 2) NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
INSERT = (
    "INSERT INTO orders (order_id, status, sku, quantity, customer_id, total) VALUES ($1, $2, $3, $4, $5, $6)"
)
SELECT = "SELECT order_id, status, sku, quantity, customer_id, total FROM orders WHERE order_id = $1"


class OrderStore(Protocol):
    """What the orders service needs from storage."""

    async def save(self, order: Order) -> None:
        """Persist an order."""
        ...

    async def get(self, order_id: str) -> Order | None:
        """Return the order or None."""
        ...


class PgOrderRepository:
    """`OrderStore` on an asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Use an existing pool."""
        self._pool = pool

    async def ensure_schema(self) -> None:
        """Create the table; safe to run on every start."""
        async with connection(self._pool) as conn:
            await conn.execute(SCHEMA)

    async def save(self, order: Order) -> None:
        """Persist an order."""
        async with connection(self._pool) as conn:
            await conn.execute(
                INSERT,
                order.order_id,
                order.status,
                order.sku,
                order.quantity,
                order.customer_id,
                order.total,
            )

    async def get(self, order_id: str) -> Order | None:
        """Return the order or None."""
        async with connection(self._pool) as conn:
            row = await conn.fetchrow(SELECT, order_id)
        return Order(**dict(row)) if row else None
