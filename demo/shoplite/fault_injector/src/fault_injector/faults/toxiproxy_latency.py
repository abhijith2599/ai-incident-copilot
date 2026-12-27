"""Slow answers on one network hop.

The latency alert needs a route's median above 750 ms: variations 1 and 2 page, 3 (300 ms) and 4 (400 ms) do
not page.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from fault_injector.constants import DecoyKind, FaultId, Symptom
from fault_injector.errors import InjectorError
from fault_injector.faults.base import FaultContext, InjectionResult


@dataclass(frozen=True)
class LatencyVariation:
    """Which hop is slowed, by how much, and the service at its far end."""

    proxy: str
    latency_ms: int
    jitter_ms: int
    service: str
    pages: bool = True
    symptom: Symptom = Symptom.LATENCY
    markers: tuple[str, ...] = ()  # slowness leaves no text behind


VARIATIONS: Final[Mapping[int, LatencyVariation]] = {
    1: LatencyVariation("payments_to_inventory", 800, 100, "inventory"),
    2: LatencyVariation("orders_to_payments", 1500, 200, "payments"),
    3: LatencyVariation("payments_to_inventory", 300, 50, "inventory", pages=False),
    4: LatencyVariation("inventory_to_redis", 400, 50, "shoplite-redis", pages=False),
}


class ToxiproxyLatency:
    """Adds latency to one Toxiproxy proxy."""

    fault_id = FaultId.TOXIPROXY_LATENCY
    variations = VARIATIONS
    looks_like: DecoyKind | None = None

    def inject(self, ctx: FaultContext, variation: int) -> InjectionResult:
        """Add the toxic. It applies to open connections too, so it is in effect when the API answers."""
        chosen = VARIATIONS[variation]
        ctx.toxiproxy.add_latency(chosen.proxy, chosen.latency_ms, chosen.jitter_ms)
        started_at = ctx.now()
        if ctx.toxiproxy.altered_proxies() != [chosen.proxy]:
            raise InjectorError(f"{chosen.proxy} is not the only altered proxy")
        return InjectionResult(
            root_cause_service=chosen.service,
            root_cause=(
                f"Responses from {chosen.service} arrive {chosen.latency_ms} ms late (hop {chosen.proxy})."
            ),
            expected_action={"type": "toxiproxy_disable", "proxy": chosen.proxy},
            params={
                "proxy": chosen.proxy,
                "latency_ms": chosen.latency_ms,
                "jitter_ms": chosen.jitter_ms,
            },
            started_at=started_at,
        )

    def clear(self, ctx: FaultContext) -> bool:
        """Remove every toxic."""
        was_active = bool(ctx.toxiproxy.altered_proxies())
        ctx.toxiproxy.reset()
        return was_active
