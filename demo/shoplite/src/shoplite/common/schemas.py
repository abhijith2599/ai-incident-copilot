"""Wire models used by more than one service."""

from decimal import Decimal

from pydantic import BaseModel, Field


class StockItem(BaseModel):
    """A product as inventory reports it and the gateway returns it."""

    sku: str
    name: str
    price: Decimal
    available: int = Field(ge=0)
