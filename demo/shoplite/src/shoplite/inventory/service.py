"""Inventory use cases: read stock through the cache, reserve stock."""

from uuid import uuid4

from shoplite.common.cache import KeyValue
from shoplite.common.constants import MAX_LOGGED_SKU_CHARS, STOCK_CACHE_TTL_S
from shoplite.common.errors import ConflictError, NotFoundError
from shoplite.common.logging import get_logger
from shoplite.common.schemas import StockItem
from shoplite.inventory.repository import StockStore
from shoplite.inventory.schemas import Reservation, ReservationRequest

log = get_logger(__name__)


def _unknown_sku(sku: str) -> NotFoundError:
    """Log what was asked for, on one line and without characters nobody can see."""
    shown = "".join(char for char in sku[:MAX_LOGGED_SKU_CHARS] if char.isprintable())
    message = f"unknown sku {shown}"
    log.warning(message)
    return NotFoundError(message)


def _cache_key(sku: str) -> str:
    return f"stock:{sku}"


async def get_stock(store: StockStore, cache: KeyValue, sku: str) -> StockItem:
    """Return a product; Redis first, Postgres on a miss. A Redis failure is raised, not hidden."""
    cached = await cache.get(_cache_key(sku))
    if cached is not None:
        return StockItem.model_validate_json(cached)
    item = await store.get_stock(sku)
    if item is None:
        raise _unknown_sku(sku)
    await cache.set(_cache_key(sku), item.model_dump_json(), STOCK_CACHE_TTL_S)
    return item


async def reserve_stock(store: StockStore, cache: KeyValue, request: ReservationRequest) -> Reservation:
    """Hold stock for an order, or fail with 404 (unknown sku) or 409 (not enough stock)."""
    item = await store.get_stock(request.sku)
    if item is None:
        raise _unknown_sku(request.sku)
    reservation_id = uuid4().hex
    if not await store.reserve(reservation_id, request.sku, request.quantity, request.order_id):
        raise ConflictError(f"not enough stock for {request.sku}")
    await cache.delete(_cache_key(request.sku))
    return Reservation(
        reservation_id=reservation_id, sku=request.sku, quantity=request.quantity, unit_price=item.price
    )
