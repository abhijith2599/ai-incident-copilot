import json
from decimal import Decimal

import pytest

from shoplite.common.errors import ConflictError, NotFoundError
from shoplite.common.logging import configure_logging
from shoplite.common.schemas import StockItem
from shoplite.inventory import service
from shoplite.inventory.schemas import ReservationRequest
from tests.conftest import FakeCache

ITEM = StockItem(sku="SKU-001", name="Canvas Backpack", price=Decimal("49.99"), available=3)


class FakeStore:
    def __init__(self) -> None:
        self.items = {ITEM.sku: ITEM}
        self.reads = 0

    async def get_stock(self, sku: str) -> StockItem | None:
        self.reads += 1
        return self.items.get(sku)

    async def reserve(self, reservation_id: str, sku: str, quantity: int, order_id: str) -> bool:
        item = self.items[sku]
        if item.available < quantity:
            return False
        self.items[sku] = item.model_copy(update={"available": item.available - quantity})
        return True


async def test_reservation_fails_409_when_insufficient() -> None:
    with pytest.raises(ConflictError) as raised:
        await service.reserve_stock(
            FakeStore(), FakeCache(), ReservationRequest(sku="SKU-001", quantity=4, order_id="o1")
        )
    assert raised.value.status == 409


async def test_reservation_returns_unit_price_and_drops_cache() -> None:
    cache = FakeCache()
    store = FakeStore()
    await service.get_stock(store, cache, "SKU-001")
    reservation = await service.reserve_stock(
        store, cache, ReservationRequest(sku="SKU-001", quantity=2, order_id="o1")
    )
    assert reservation.unit_price == Decimal("49.99")
    assert "stock:SKU-001" not in cache.data


async def test_unknown_sku_is_404() -> None:
    with pytest.raises(NotFoundError):
        await service.get_stock(FakeStore(), FakeCache(), "nope")


async def test_stock_read_falls_back_to_db_on_cache_miss() -> None:
    cache = FakeCache()
    store = FakeStore()
    first = await service.get_stock(store, cache, "SKU-001")
    second = await service.get_stock(store, cache, "SKU-001")
    assert first == second == ITEM
    assert store.reads == 1
    assert "stock:SKU-001" in cache.data


HOSTILE = "SKU-1\nERROR fake line\u202e\x1b[31m and more " + "x" * 500


@pytest.mark.parametrize("path", ["read", "reserve"])
async def test_an_unknown_sku_is_logged_on_one_short_visible_line(
    path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("inventory")
    with pytest.raises(NotFoundError) as raised:
        if path == "read":
            await service.get_stock(FakeStore(), FakeCache(), HOSTILE)
        else:
            request = ReservationRequest(sku=HOSTILE, quantity=1, order_id="o1")
            await service.reserve_stock(FakeStore(), FakeCache(), request)
    detail = raised.value.detail
    assert detail.startswith("unknown sku SKU-1ERROR fake line[31m and more xxx")
    assert len(detail) <= len("unknown sku ") + 200
    assert detail.isprintable()
    (line,) = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert (line["level"], line["message"]) == ("warning", detail)
