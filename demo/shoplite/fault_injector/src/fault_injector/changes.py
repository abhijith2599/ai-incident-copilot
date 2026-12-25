"""Ordinary changes, so that a deploy is not by itself a sign of trouble."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from fault_injector.constants import Service
from fault_injector.errors import InjectorError


@dataclass(frozen=True)
class OrdinaryChange:
    """One line of a service that has several equally good versions; each release moves to the next."""

    file: str
    versions: tuple[str, ...]
    message: str

    def next_version(self, text: str) -> str:
        """Return the file with the line's next version."""
        present = [version for version in self.versions if text.count(version) == 1]
        if len(present) != 1:
            raise InjectorError(f"{self.file} no longer has the line that ordinary releases change")
        following = self.versions[(self.versions.index(present[0]) + 1) % len(self.versions)]
        return text.replace(present[0], following)


CHANGES: Final[Mapping[Service, OrdinaryChange]] = {
    Service.GATEWAY: OrdinaryChange(
        file="src/shoplite/gateway/router.py",
        versions=('"""Place an order."""', '"""Place an order for one product."""'),
        message="reword checkout endpoint description",
    ),
    Service.ORDERS: OrdinaryChange(
        file="src/shoplite/common/constants.py",
        versions=("IDEMPOTENCY_TTL_S = 3600\n", "IDEMPOTENCY_TTL_S = 7200\n", "IDEMPOTENCY_TTL_S = 5400\n"),
        message="adjust idempotency key lifetime",
    ),
    Service.PAYMENTS: OrdinaryChange(
        file="src/shoplite/payments/router.py",
        versions=('"""Charge an order."""', '"""Charge an order once."""'),
        message="reword payment endpoint description",
    ),
    Service.INVENTORY: OrdinaryChange(
        file="src/shoplite/common/constants.py",
        versions=("STOCK_CACHE_TTL_S = 30\n", "STOCK_CACHE_TTL_S = 45\n", "STOCK_CACHE_TTL_S = 60\n"),
        message="adjust stock cache lifetime",
    ),
}
