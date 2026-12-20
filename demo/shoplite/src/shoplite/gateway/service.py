"""Gateway use cases. It never retries: a downstream failure must show up as a 502 at the edge."""

from uuid import uuid4

import httpx

from shoplite.common.constants import IDEMPOTENCY_HEADER
from shoplite.common.http import call_upstream
from shoplite.common.schemas import StockItem
from shoplite.gateway.schemas import CheckoutRequest, CheckoutResult


async def get_product(client: httpx.AsyncClient, inventory_url: str, sku: str) -> StockItem:
    """Read a product from inventory."""
    return StockItem.model_validate(await call_upstream(client, "GET", f"{inventory_url}/stock/{sku}"))


async def place_checkout(
    client: httpx.AsyncClient, orders_url: str, request: CheckoutRequest, idempotency_key: str | None
) -> CheckoutResult:
    """Create an order for the shopper; a missing idempotency key is generated."""
    order = await call_upstream(
        client,
        "POST",
        f"{orders_url}/orders",
        json=request.model_dump(),
        headers={IDEMPOTENCY_HEADER: idempotency_key or uuid4().hex},
    )
    return CheckoutResult.model_validate(order)
