"""Orders use cases: create an order exactly once per idempotency key, read it back."""

from uuid import uuid4

from shoplite.common.cache import KeyValue
from shoplite.common.constants import IDEMPOTENCY_TTL_S
from shoplite.common.errors import ConflictError, NotFoundError
from shoplite.common.http import call_upstream
from shoplite.orders.deps import OrdersDeps
from shoplite.orders.repository import OrderStore
from shoplite.orders.schemas import Order, OrderRequest

CONFIRMED = "confirmed"


def _idempotency_key(key: str) -> str:
    return f"idem:{key}"


async def _existing_order(store: OrderStore, cache: KeyValue, key: str) -> Order | None:
    order_id = await cache.get(_idempotency_key(key))
    return await store.get(order_id) if order_id else None


async def create_order(deps: OrdersDeps, order_request: OrderRequest, key: str) -> Order:
    """Charge and store an order; the same idempotency key always returns the same order."""
    store, cache = deps.store, deps.cache
    order_id = uuid4().hex
    if not await cache.set_if_absent(_idempotency_key(key), order_id, IDEMPOTENCY_TTL_S):
        existing = await _existing_order(store, cache, key)
        if existing is None:
            raise ConflictError("an order with this idempotency key is still being processed")
        return existing
    try:
        payment = await call_upstream(
            deps.client,
            "POST",
            f"{deps.payments_url}/payments",
            json={"order_id": order_id, "sku": order_request.sku, "quantity": order_request.quantity},
        )
    except Exception:
        await cache.delete(_idempotency_key(key))
        raise
    order = Order(
        order_id=order_id,
        status=CONFIRMED,
        sku=order_request.sku,
        quantity=order_request.quantity,
        customer_id=order_request.customer_id,
        total=payment["amount"],
    )
    await store.save(order)
    return order


async def get_order(store: OrderStore, order_id: str) -> Order:
    """Return an order or fail with 404."""
    order = await store.get(order_id)
    if order is None:
        raise NotFoundError(f"unknown order {order_id}")
    return order
