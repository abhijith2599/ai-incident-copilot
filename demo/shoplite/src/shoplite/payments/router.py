"""Payments HTTP routes."""

from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request

from shoplite.payments import service
from shoplite.payments.repository import PaymentStore
from shoplite.payments.schemas import Payment, PaymentRequest

router = APIRouter()


@dataclass
class PaymentsDeps:
    """What the routes use; built in the app lifespan."""

    store: PaymentStore
    client: httpx.AsyncClient
    inventory_url: str


def get_deps(request: Request) -> PaymentsDeps:
    """Return the dependencies the lifespan stored on the app."""
    deps: PaymentsDeps = request.app.state.deps
    return deps


Deps = Annotated[PaymentsDeps, Depends(get_deps)]


@router.post("/payments", status_code=201)
async def create_payment(body: PaymentRequest, deps: Deps) -> Payment:
    """Charge an order."""
    return await service.charge_payment(deps.store, deps.client, deps.inventory_url, body)
