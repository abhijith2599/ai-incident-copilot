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
"""
INSERT = "INSERT INTO payments (payment_id, order_id, amount, status) VALUES ($1, $2, $3, $4)"


class PaymentStore(Protocol):
    """What the payments service needs from storage."""

    async def save(self, payment_id: str, order_id: str, amount: Decimal, status: str) -> Payment:
        """Persist a payment and return it."""
        ...


class PgPaymentRepository:
    """`PaymentStore` on an asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Use an existing pool."""
        self._pool = pool

    async def ensure_schema(self) -> None:
        """Create the table; safe to run on every start."""
        await self._pool.execute(SCHEMA)

    async def save(self, payment_id: str, order_id: str, amount: Decimal, status: str) -> Payment:
        """Persist a payment and return it."""
        await self._pool.execute(INSERT, payment_id, order_id, amount, status)
        return Payment(payment_id=payment_id, order_id=order_id, amount=amount, status=status)
