"""Inventory HTTP routes."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from shoplite.common.cache import KeyValue
from shoplite.common.schemas import StockItem
from shoplite.inventory import service
from shoplite.inventory.repository import StockStore
from shoplite.inventory.schemas import Reservation, ReservationRequest

router = APIRouter()


@dataclass
class InventoryDeps:
    """What the routes use; built in the app lifespan."""

    store: StockStore
    cache: KeyValue


def get_deps(request: Request) -> InventoryDeps:
    """Return the dependencies the lifespan stored on the app."""
    deps: InventoryDeps = request.app.state.deps
    return deps


Deps = Annotated[InventoryDeps, Depends(get_deps)]


@router.get("/stock/{sku}")
async def read_stock(sku: str, deps: Deps) -> StockItem:
    """Return one product with its available quantity."""
    return await service.get_stock(deps.store, deps.cache, sku)


@router.post("/reservations", status_code=201)
async def create_reservation(body: ReservationRequest, deps: Deps) -> Reservation:
    """Reserve stock for an order."""
    return await service.reserve_stock(deps.store, deps.cache, body)
