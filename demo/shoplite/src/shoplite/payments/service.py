"""Payments use case: reserve the stock, price it, record the charge."""

from decimal import ROUND_HALF_EVEN, Decimal
from uuid import uuid4

import httpx

from shoplite.common.constants import MONEY_QUANTUM, TAX_MULTIPLIER
from shoplite.common.errors import ConflictError
from shoplite.common.http import call_upstream
from shoplite.payments.repository import PaymentStore
from shoplite.payments.schemas import Payment, PaymentRequest

CHARGED = "charged"
IN_PROGRESS = "a payment for this order is in progress"
MISMATCH = "this order already has a payment for a different request"


def round_amount(amount: Decimal) -> Decimal:
    """Round to cents, half to even (banker's rounding)."""
    return amount.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_EVEN)


def _same_request(payment: Payment, request: PaymentRequest) -> bool:
    return payment.sku == request.sku and payment.quantity == request.quantity


async def _existing(store: PaymentStore, request: PaymentRequest) -> Payment:
    """Answer a caller that lost the claim: the charged payment, or 409 (generic, no details)."""
    payment = await store.get_by_order(request.order_id)
    if payment is None:
        raise ConflictError(IN_PROGRESS)
    if not _same_request(payment, request):
        raise ConflictError(MISMATCH)
    if payment.status != CHARGED:
        raise ConflictError(IN_PROGRESS)
    return payment


async def charge_payment(
    store: PaymentStore, client: httpx.AsyncClient, inventory_url: str, request: PaymentRequest
) -> Payment:
    """Claim the order, reserve stock at inventory, then record price x quantity plus tax.

    `order_id` is the idempotency key. The claim is a pending row inserted atomically, so only one
    caller reserves stock; a repeat of a charged order returns the same payment and charges nothing.
    If the reservation fails the claim is released so a retry can try again.
    """
    if not await store.claim(uuid4().hex, request.order_id, request.sku, request.quantity):
        return await _existing(store, request)
    try:
        reservation = await call_upstream(
            client,
            "POST",
            f"{inventory_url}/reservations",
            json={"sku": request.sku, "quantity": request.quantity, "order_id": request.order_id},
        )
    except BaseException:
        await store.release(request.order_id)
        raise
    unit_price = Decimal(str(reservation["unit_price"]))
    amount = round_amount(unit_price * request.quantity * TAX_MULTIPLIER)
    return await store.mark_charged(request.order_id, amount)
