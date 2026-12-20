"""Postgres access for payments."""

from decimal import Decimal
from typing import Protocol

import asyncpg

from shoplite.payments.schemas import Payment

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments (
    payment_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount NUMERIC(12, 2) NOT NULL,
    status TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS payments_order_id_key ON payments (order_id);
"""
INSERT = (
    "INSERT INTO payments (payment_id, order_id, amount, status) VALUES ($1, $2, $3, $4) "
    "ON CONFLICT (order_id) DO NOTHING"
)
SELECT_BY_ORDER = "SELECT payment_id, order_id, amount, status FROM payments WHERE order_id = $1"


class PaymentStore(Protocol):
    """What the payments service needs from storage."""

    async def get_by_order(self, order_id: str) -> Payment | None:
        """Return the payment already recorded for an order, or None."""
        ...

    async def save(self, payment_id: str, order_id: str, amount: Decimal, status: str) -> Payment:
        """Persist a payment, or return the one already recorded for the order."""
        ...


class PgPaymentRepository:
    """`PaymentStore` on an asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Use an existing pool."""
        self._pool = pool

    async def ensure_schema(self) -> None:
        """Create the table; safe to run on every start."""
        await self._pool.execute(SCHEMA)

    async def get_by_order(self, order_id: str) -> Payment | None:
        """Return the payment already recorded for an order, or None."""
        row = await self._pool.fetchrow(SELECT_BY_ORDER, order_id)
        return Payment(**dict(row)) if row else None

    async def save(self, payment_id: str, order_id: str, amount: Decimal, status: str) -> Payment:
        """Persist a payment, or return the one a concurrent call recorded for the same order."""
        await self._pool.execute(INSERT, payment_id, order_id, amount, status)
        stored = await self.get_by_order(order_id)
        if stored is None:
            raise RuntimeError("payment missing right after insert")
        return stored
