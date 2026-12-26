"""Ordinary changes, so that a deploy is not by itself a sign of trouble.

Every commit takes its message from the same pool, breaking and clean-up commits included, and many changes
touch the same code as the breaking ones: neither a message nor the size of a diff points at the culprit.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from fault_injector.constants import Service
from fault_injector.errors import InjectorError

# Each has to be true of a reworded docstring, a constant and a small refactoring.
MESSAGES: Final = (
    "tidy {service} module",
    "small {service} cleanup",
    "refactor {service} internals",
    "minor {service} improvements",
    "{service}: readability pass",
    "{service}: small refactoring",
    "simplify {service} code",
    "polish {service} code",
)


@dataclass(frozen=True)
class OrdinaryChange:
    """Some lines of a service that have several equally good versions; each release moves to the next."""

    file: str
    versions: tuple[str, ...]

    def next_version(self, text: str) -> str:
        """Return the file with the next version of the lines."""
        present = [version for version in self.versions if text.count(version) == 1]
        if len(present) != 1:
            raise InjectorError(f"{self.file} no longer has the lines that ordinary releases change")
        following = self.versions[(self.versions.index(present[0]) + 1) % len(self.versions)]
        return text.replace(present[0], following)


GATEWAY_CHANGES: Final = (
    OrdinaryChange(
        file="src/shoplite/gateway/router.py",
        versions=('"""Place an order."""', '"""Place an order for one product."""'),
    ),
    OrdinaryChange(
        file="src/shoplite/gateway/service.py",
        versions=(
            "    return StockItem.model_validate("
            'await call_upstream(client, "GET", f"{inventory_url}/stock/{sku}"))\n',
            '    stock = await call_upstream(client, "GET", f"{inventory_url}/stock/{sku}")\n'
            "    return StockItem.model_validate(stock)\n",
        ),
    ),
    OrdinaryChange(
        file="src/shoplite/gateway/service.py",
        versions=(
            "    order = await call_upstream(\n"
            "        client,\n"
            '        "POST",\n'
            '        f"{orders_url}/orders",\n'
            "        json=request.model_dump(),\n"
            "        headers={IDEMPOTENCY_HEADER: idempotency_key or uuid4().hex},\n"
            "    )\n",
            "    body = request.model_dump()\n"
            "    headers = {IDEMPOTENCY_HEADER: idempotency_key or uuid4().hex}\n"
            '    url = f"{orders_url}/orders"\n'
            '    order = await call_upstream(client, "POST", url, json=body, headers=headers)\n',
        ),
    ),
)
ORDERS_CHANGES: Final = (
    OrdinaryChange(
        file="src/shoplite/common/constants.py",
        versions=("IDEMPOTENCY_TTL_S = 3600\n", "IDEMPOTENCY_TTL_S = 7200\n", "IDEMPOTENCY_TTL_S = 5400\n"),
    ),
    OrdinaryChange(
        file="src/shoplite/orders/service.py",
        versions=(
            '    raw = f"{order_request.sku}|{order_request.quantity}|{order_request.customer_id}"\n'
            "    return hashlib.sha256(raw.encode()).hexdigest()\n",
            "    parts = (order_request.sku, str(order_request.quantity), order_request.customer_id)\n"
            '    return hashlib.sha256("|".join(parts).encode()).hexdigest()\n',
        ),
    ),
    OrdinaryChange(
        file="src/shoplite/orders/service.py",
        versions=(
            "    return json.dumps(\n"
            '        {"order_id": order_id, "fingerprint": fingerprint, '
            '"state": state, "amount": str(amount or "")}\n'
            "    )\n",
            '    total = str(amount or "")\n'
            '    claim = {"order_id": order_id, "fingerprint": fingerprint, '
            '"state": state, "amount": total}\n'
            "    return json.dumps(claim)\n",
        ),
    ),
)
PAYMENTS_CHANGES: Final = (
    OrdinaryChange(
        file="src/shoplite/payments/router.py",
        versions=('"""Charge an order."""', '"""Charge an order once."""'),
    ),
    OrdinaryChange(
        file="src/shoplite/payments/service.py",
        versions=(
            "    return payment.sku == request.sku and payment.quantity == request.quantity\n",
            "    return (payment.sku, payment.quantity) == (request.sku, request.quantity)\n",
        ),
    ),
    OrdinaryChange(
        file="src/shoplite/payments/service.py",
        versions=(
            '    unit_price = Decimal(str(reservation["unit_price"]))\n'
            "    amount = round_amount(unit_price * request.quantity * TAX_MULTIPLIER)\n"
            "    return await store.mark_charged(request.order_id, amount)\n",
            '    net = Decimal(str(reservation["unit_price"])) * request.quantity\n'
            "    return await store.mark_charged(request.order_id, round_amount(net * TAX_MULTIPLIER))\n",
        ),
    ),
)
INVENTORY_CHANGES: Final = (
    OrdinaryChange(
        file="src/shoplite/common/constants.py",
        versions=("STOCK_CACHE_TTL_S = 30\n", "STOCK_CACHE_TTL_S = 45\n", "STOCK_CACHE_TTL_S = 60\n"),
    ),
    OrdinaryChange(
        file="src/shoplite/inventory/service.py",
        versions=(
            "    await cache.set(_cache_key(sku), item.model_dump_json(), STOCK_CACHE_TTL_S)\n",
            "    payload = item.model_dump_json()\n"
            "    await cache.set(_cache_key(sku), payload, STOCK_CACHE_TTL_S)\n",
        ),
    ),
    OrdinaryChange(
        file="src/shoplite/inventory/service.py",
        versions=(
            "    return Reservation(\n"
            "        reservation_id=reservation_id, sku=request.sku, "
            "quantity=request.quantity, unit_price=item.price\n"
            "    )\n",
            '    held = {"sku": request.sku, "quantity": request.quantity}\n'
            "    return Reservation(reservation_id=reservation_id, unit_price=item.price, **held)\n",
        ),
    ),
)
CHANGES: Final[Mapping[Service, tuple[OrdinaryChange, ...]]] = {
    Service.GATEWAY: GATEWAY_CHANGES,
    Service.ORDERS: ORDERS_CHANGES,
    Service.PAYMENTS: PAYMENTS_CHANGES,
    Service.INVENTORY: INVENTORY_CHANGES,
}
