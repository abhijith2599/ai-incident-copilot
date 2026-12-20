"""Inventory request and response models."""

from decimal import Decimal

from pydantic import BaseModel, Field


class ReservationRequest(BaseModel):
    """Hold stock for an order."""

    sku: str
    quantity: int = Field(gt=0)
    order_id: str


class Reservation(BaseModel):
    """A confirmed hold, with the unit price payments charges against."""

    reservation_id: str
    sku: str
    quantity: int
    unit_price: Decimal
