"""Slow answers on one network hop.

The latency alert needs a route's median above 750 ms, and every variation adds more than that to a route.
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
    address: str  # what the callers connect to; telemetry names only this
    latency_ms: int
    jitter_ms: int
    service: str
    carries_text: bool = True
    symptom: Symptom = Symptom.LATENCY
    markers: tuple[str, ...] = ()  # slowness leaves no text behind


PAYMENTS_TO_INVENTORY: Final = ("payments_to_inventory", "inventory-upstream:18204")
VARIATIONS: Final[Mapping[int, LatencyVariation]] = {
    1: LatencyVariation(*PAYMENTS_TO_INVENTORY, 800, 100, "inventory"),
    2: LatencyVariation("orders_to_payments", "payments-upstream:18103", 1500, 200, "payments"),
    3: LatencyVariation("gateway_to_inventory", "inventory-upstream:18104", 900, 100, "inventory"),
    4: LatencyVariation("inventory_to_redis", "redis-upstream:16379", 850, 50, "shoplite-redis"),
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
            expected_action={"type": "reset_connection", "address": chosen.address},
            accepted_categories=("network",),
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
