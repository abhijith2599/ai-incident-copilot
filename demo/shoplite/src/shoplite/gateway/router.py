"""Gateway HTTP routes: the edge the alerts watch."""

from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Header, Request

from shoplite.common.constants import IDEMPOTENCY_HEADER
from shoplite.common.schemas import StockItem
from shoplite.gateway import service
from shoplite.gateway.schemas import CheckoutRequest, CheckoutResult

router = APIRouter()


@dataclass
class GatewayDeps:
    """What the routes use; built in the app lifespan."""

    client: httpx.AsyncClient
    orders_url: str
    inventory_url: str


def get_deps(request: Request) -> GatewayDeps:
    """Return the dependencies the lifespan stored on the app."""
    deps: GatewayDeps = request.app.state.deps
    return deps


Deps = Annotated[GatewayDeps, Depends(get_deps)]


@router.get("/products/{sku}")
async def read_product(sku: str, deps: Deps) -> StockItem:
    """Return a product and its availability."""
    return await service.get_product(deps.client, deps.inventory_url, sku)


@router.post("/checkout", status_code=201)
async def checkout(
    body: CheckoutRequest,
    deps: Deps,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER)] = None,
) -> CheckoutResult:
    """Place an order."""
    return await service.place_checkout(deps.client, deps.orders_url, body, idempotency_key)
