"""Payments use case: reserve the stock, price it, record the charge."""

from decimal import ROUND_HALF_EVEN, Decimal
from uuid import uuid4

import httpx

from shoplite.common.constants import MONEY_QUANTUM, TAX_MULTIPLIER
from shoplite.common.http import call_upstream
from shoplite.payments.repository import PaymentStore
from shoplite.payments.schemas import Payment, PaymentRequest

CHARGED = "charged"


def round_amount(amount: Decimal) -> Decimal:
    """Round to cents, half to even (banker's rounding)."""
    return amount.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_EVEN)


async def charge_payment(
    store: PaymentStore, client: httpx.AsyncClient, inventory_url: str, request: PaymentRequest
) -> Payment:
    """Reserve stock at inventory, then record a charge for price x quantity plus tax.

    `order_id` is the idempotency key: a repeated call returns the existing payment and charges nothing.
    """
    existing = await store.get_by_order(request.order_id)
    if existing is not None:
        return existing
    reservation = await call_upstream(
        client,
        "POST",
        f"{inventory_url}/reservations",
        json={"sku": request.sku, "quantity": request.quantity, "order_id": request.order_id},
    )
    unit_price = Decimal(str(reservation["unit_price"]))
    amount = round_amount(unit_price * request.quantity * TAX_MULTIPLIER)
    return await store.save(uuid4().hex, request.order_id, amount, CHARGED)
