"""Postgres access for payments."""

from decimal import Decimal
from typing import Protocol

import asyncpg

from shoplite.common.db import connection
from shoplite.payments.schemas import Payment

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments (
    payment_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount NUMERIC(12, 2) NOT NULL,
    status TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE payments ADD COLUMN IF NOT EXISTS sku TEXT NOT NULL DEFAULT '';
ALTER TABLE payments ADD COLUMN IF NOT EXISTS quantity INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS payments_order_id_key ON payments (order_id);
"""
CLAIM = (
    "INSERT INTO payments (payment_id, order_id, amount, status, sku, quantity) "
    "VALUES ($1, $2, 0, 'pending', $3, $4) ON CONFLICT (order_id) DO NOTHING RETURNING payment_id"
)
MARK_CHARGED = (
    "UPDATE payments SET amount = $2, status = 'charged' WHERE order_id = $1 AND status = 'pending'"
)
RELEASE = "DELETE FROM payments WHERE order_id = $1 AND status = 'pending'"
SELECT_BY_ORDER = (
    "SELECT payment_id, order_id, amount, status, sku, quantity FROM payments WHERE order_id = $1"
)


class PaymentStore(Protocol):
    """What the payments service needs from storage."""

    async def get_by_order(self, order_id: str) -> Payment | None:
        """Return the payment recorded for an order, or None."""
        ...

    async def claim(self, payment_id: str, order_id: str, sku: str, quantity: int) -> bool:
        """Atomically record a pending payment for the order; False if one already exists."""
        ...

    async def mark_charged(self, order_id: str, amount: Decimal) -> Payment:
        """Turn the order's pending payment into a charged one."""
        ...

    async def release(self, order_id: str) -> None:
        """Delete the order's pending payment so a retry can claim it again."""
        ...


class PgPaymentRepository:
    """`PaymentStore` on an asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Use an existing pool."""
        self._pool = pool

    async def ensure_schema(self) -> None:
        """Create the table; safe to run on every start."""
        async with connection(self._pool) as conn:
            await conn.execute(SCHEMA)

    async def get_by_order(self, order_id: str) -> Payment | None:
        """Return the payment recorded for an order, or None."""
        async with connection(self._pool) as conn:
            row = await conn.fetchrow(SELECT_BY_ORDER, order_id)
        return Payment(**dict(row)) if row else None

    async def claim(self, payment_id: str, order_id: str, sku: str, quantity: int) -> bool:
        """Insert a pending payment; the unique order_id index lets exactly one caller win."""
        async with connection(self._pool) as conn:
            return await conn.fetchval(CLAIM, payment_id, order_id, sku, quantity) is not None

    async def mark_charged(self, order_id: str, amount: Decimal) -> Payment:
        """Record the amount and mark the claimed payment charged."""
        async with connection(self._pool) as conn:
            await conn.execute(MARK_CHARGED, order_id, amount)
        stored = await self.get_by_order(order_id)
        if stored is None:
            raise RuntimeError("payment missing after charge")
        return stored

    async def release(self, order_id: str) -> None:
        """Delete a pending payment."""
        async with connection(self._pool) as conn:
            await conn.execute(RELEASE, order_id)
