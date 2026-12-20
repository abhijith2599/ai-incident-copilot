"""Orders use cases: create an order exactly once per idempotency key, read it back."""

import hashlib
import json
from uuid import uuid4

from shoplite.common.constants import IDEMPOTENCY_TTL_S
from shoplite.common.errors import ConflictError, NotFoundError
from shoplite.common.http import call_upstream
from shoplite.orders.deps import OrdersDeps
from shoplite.orders.repository import OrderStore
from shoplite.orders.schemas import Order, OrderRequest

CONFIRMED = "confirmed"


def _idempotency_key(key: str) -> str:
    return f"idem:{key}"


def _fingerprint(order_request: OrderRequest) -> str:
    """Hash of the request body, so a reused key with a different body is detectable."""
    raw = f"{order_request.sku}|{order_request.quantity}|{order_request.customer_id}"
    return hashlib.sha256(raw.encode()).hexdigest()


async def _replay(deps: OrdersDeps, key: str, fingerprint: str) -> Order:
    """Answer a repeated key: the stored order, or 409 when it differs or is still in flight."""
    raw = await deps.cache.get(_idempotency_key(key))
    claim = json.loads(raw) if raw else None
    if claim is None:
        raise ConflictError("an order with this idempotency key is still being processed")
    if claim["fingerprint"] != fingerprint:
        raise ConflictError("this idempotency key was already used with a different request")
    existing = await deps.store.get(claim["order_id"])
    if existing is None:
        raise ConflictError("an order with this idempotency key is still being processed")
    return existing


async def _charge_and_save(deps: OrdersDeps, order_request: OrderRequest, order_id: str) -> Order:
    payment = await call_upstream(
        deps.client,
        "POST",
        f"{deps.payments_url}/payments",
        json={"order_id": order_id, "sku": order_request.sku, "quantity": order_request.quantity},
    )
    order = Order(
        order_id=order_id,
        status=CONFIRMED,
        sku=order_request.sku,
        quantity=order_request.quantity,
        customer_id=order_request.customer_id,
        total=payment["amount"],
    )
    await deps.store.save(order)
    return order


async def create_order(deps: OrdersDeps, order_request: OrderRequest, key: str) -> Order:
    """Charge and store an order; the same idempotency key and body always return the same order.

    The key is released on any failure, cancellation included, so the caller can retry.
    """
    order_id = uuid4().hex
    fingerprint = _fingerprint(order_request)
    claim = json.dumps({"order_id": order_id, "fingerprint": fingerprint})
    if not await deps.cache.set_if_absent(_idempotency_key(key), claim, IDEMPOTENCY_TTL_S):
        return await _replay(deps, key, fingerprint)
    try:
        return await _charge_and_save(deps, order_request, order_id)
    except BaseException:
        await deps.cache.delete(_idempotency_key(key))
        raise


async def get_order(store: OrderStore, order_id: str) -> Order:
    """Return an order or fail with 404."""
    order = await store.get(order_id)
    if order is None:
        raise NotFoundError(f"unknown order {order_id}")
    return order
