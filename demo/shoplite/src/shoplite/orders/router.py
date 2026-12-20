"""Orders HTTP routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from shoplite.common.constants import IDEMPOTENCY_HEADER
from shoplite.orders import service
from shoplite.orders.deps import OrdersDeps
from shoplite.orders.schemas import Order, OrderRequest

router = APIRouter()


def get_deps(request: Request) -> OrdersDeps:
    """Return the dependencies the lifespan stored on the app."""
    deps: OrdersDeps = request.app.state.deps
    return deps


Deps = Annotated[OrdersDeps, Depends(get_deps)]


@router.post("/orders", status_code=201)
async def create_order(
    body: OrderRequest, deps: Deps, idempotency_key: Annotated[str, Header(alias=IDEMPOTENCY_HEADER)]
) -> Order:
    """Place an order; a repeated Idempotency-Key returns the original order."""
    return await service.create_order(deps, body, idempotency_key)


@router.get("/orders/{order_id}")
async def read_order(order_id: str, deps: Deps) -> Order:
    """Return one order."""
    return await service.get_order(deps.store, order_id)
