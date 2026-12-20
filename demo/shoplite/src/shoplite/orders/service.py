"""Orders use cases: create an order exactly once per idempotency key, read it back."""

import hashlib
import hmac
import json
from decimal import Decimal

from shoplite.common.constants import IDEMPOTENCY_TTL_S
from shoplite.common.errors import ConflictError, NotFoundError
from shoplite.common.http import call_upstream
from shoplite.orders.deps import OrdersDeps
from shoplite.orders.repository import OrderStore
from shoplite.orders.schemas import Order, OrderRequest

CONFIRMED = "confirmed"
CHARGING = "charging"
CHARGED = "charged"
ORDER_ID_LENGTH = 32
IN_FLIGHT = "an order with this idempotency key is still being processed"


def _idempotency_key(customer_id: str, key: str) -> str:
    """Cache slot scoped to the customer, so two customers can reuse the same client key."""
    return f"idem:{customer_id}:{key}"


def _order_id(secret: str, customer_id: str, key: str) -> str:
    """Keyed hash of customer and key: every retry gets the same id, and ids cannot be guessed from keys."""
    digest = hmac.new(secret.encode(), f"{customer_id}|{key}".encode(), hashlib.sha256).hexdigest()
    return digest[:ORDER_ID_LENGTH]


def _fingerprint(order_request: OrderRequest) -> str:
    """Hash of the request body, so a reused key with a different body is detectable."""
    raw = f"{order_request.sku}|{order_request.quantity}|{order_request.customer_id}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _claim(order_id: str, fingerprint: str, state: str, amount: Decimal | None = None) -> str:
    return json.dumps(
        {"order_id": order_id, "fingerprint": fingerprint, "state": state, "amount": str(amount or "")}
    )


async def _save_order(deps: OrdersDeps, order_request: OrderRequest, order_id: str, amount: Decimal) -> Order:
    order = Order(
        order_id=order_id,
        status=CONFIRMED,
        sku=order_request.sku,
        quantity=order_request.quantity,
        customer_id=order_request.customer_id,
        total=amount,
    )
    await deps.store.save(order)
    return order


async def _replay(deps: OrdersDeps, order_request: OrderRequest, key: str) -> Order:
    """Answer a repeated key: the stored order, or finish saving a charged one; 409 otherwise."""
    raw = await deps.cache.get(_idempotency_key(order_request.customer_id, key))
    if raw is None:
        raise ConflictError(IN_FLIGHT)
    claim = json.loads(raw)
    if claim["fingerprint"] != _fingerprint(order_request):
        raise ConflictError("this idempotency key was already used with a different request")
    existing = await deps.store.get(claim["order_id"])
    if existing is not None:
        return existing
    if claim["state"] != CHARGED:
        raise ConflictError(IN_FLIGHT)
    return await _save_order(deps, order_request, claim["order_id"], Decimal(claim["amount"]))


async def _charge(deps: OrdersDeps, order_request: OrderRequest, order_id: str) -> Decimal:
    """Ask payments to charge; `order_id` is its idempotency key, so a repeat never charges twice."""
    payment = await call_upstream(
        deps.client,
        "POST",
        f"{deps.payments_url}/payments",
        json={"order_id": order_id, "sku": order_request.sku, "quantity": order_request.quantity},
    )
    return Decimal(str(payment["amount"]))


async def create_order(deps: OrdersDeps, order_request: OrderRequest, key: str) -> Order:
    """Charge and store an order; the same idempotency key and body always return the same order.

    The order id is a keyed hash of customer and key, so a retry after an ambiguous failure (timeout, cancel
    after the request was sent) sends payments the same order id and its dedupe returns the existing charge
    instead of charging again. That makes releasing the claim on failure safe. Once payments accepted the
    charge the claim is kept in state "charged"; if writing that state fails, a retry still converges because
    payments returns the existing payment for the order id.
    """
    order_id = _order_id(deps.order_id_secret.get_secret_value(), order_request.customer_id, key)
    fingerprint = _fingerprint(order_request)
    slot = _idempotency_key(order_request.customer_id, key)
    if not await deps.cache.set_if_absent(slot, _claim(order_id, fingerprint, CHARGING), IDEMPOTENCY_TTL_S):
        return await _replay(deps, order_request, key)
    try:
        amount = await _charge(deps, order_request, order_id)
        await deps.cache.set(slot, _claim(order_id, fingerprint, CHARGED, amount), IDEMPOTENCY_TTL_S)
    except BaseException:
        await deps.cache.delete(slot)
        raise
    return await _save_order(deps, order_request, order_id, amount)


async def get_order(store: OrderStore, order_id: str) -> Order:
    """Return an order or fail with 404."""
    order = await store.get(order_id)
    if order is None:
        raise NotFoundError(f"unknown order {order_id}")
    return order
