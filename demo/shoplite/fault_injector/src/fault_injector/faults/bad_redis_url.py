"""A service restarted with a Redis URL that does not work."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from fault_injector.constants import REDIS_CHECK, DecoyKind, FaultId, Symptom
from fault_injector.faults.base import FaultContext, InjectionResult
from shop_control.compose import MANAGED_SETTINGS
from shop_control.constants import REDIS_URL, Service

EFFECT_TIMEOUT_S = 60


@dataclass(frozen=True)
class RedisUrlVariation:
    """The service, its new URL and what is wrong with it."""

    service: Service
    url: str
    defect: str
    markers: tuple[str, ...]
    symptom: Symptom = Symptom.ERROR_RATE

    @property
    def carries_text(self) -> bool:
        """Orders asks Redis before it calls payments, so without it no checkout gets further."""
        return self.service is Service.INVENTORY


WRONG_PORT: Final = ("redis-upstream:16380", '"server.port": 16380')
WRONG_HOST: Final = ("shoplite-redis-old",)
WRONG_DATABASE: Final = ("DB index is out of range", '"db.redis.database_index": 99')
VARIATIONS: Final[Mapping[int, RedisUrlVariation]] = {
    1: RedisUrlVariation(Service.INVENTORY, "redis://redis-upstream:16380/0", "wrong port", WRONG_PORT),
    2: RedisUrlVariation(Service.ORDERS, "redis://shoplite-redis-old:6379/0", "wrong host", WRONG_HOST),
    3: RedisUrlVariation(Service.INVENTORY, "redis://shoplite-redis-old:6379/0", "wrong host", WRONG_HOST),
    4: RedisUrlVariation(
        Service.ORDERS, "redis://shoplite-redis:6379/99", "database index out of range", WRONG_DATABASE
    ),
}
SERVICES: Final = tuple(dict.fromkeys(variation.service for variation in VARIATIONS.values()))


def _compose_variable(service: Service) -> str:
    return f"SHOPLITE_{service.upper()}_{REDIS_URL}"


class BadRedisUrl:
    """Recreates one service with a broken `REDIS_URL`."""

    fault_id = FaultId.BAD_REDIS_URL
    variations = VARIATIONS
    looks_like: DecoyKind | None = DecoyKind.RESTART

    def inject(self, ctx: FaultContext, variation: int) -> InjectionResult:
        """Recreate the service with the bad URL and wait until it reports Redis as down.

        The fault takes effect when Docker starts the replacement container: the old one never had the bad
        URL and the new one never has a good one. The wait for its health check does not count.
        """
        chosen = VARIATIONS[variation]
        variable = _compose_variable(chosen.service)
        ctx.runtime_env.set(variable, chosen.url)
        container = ctx.compose.recreate(chosen.service, changing={REDIS_URL})
        ctx.stack.wait_until_failing(chosen.service, REDIS_CHECK, EFFECT_TIMEOUT_S)
        return InjectionResult(
            root_cause_service=chosen.service,
            root_cause=f"{chosen.service} was restarted with a bad {REDIS_URL} ({chosen.defect}).",
            expected_action={
                "type": "restore_setting",
                "service": chosen.service.value,
                "setting": REDIS_URL,
            },
            accepted_categories=("configuration",),
            params={"service": chosen.service.value, "redis_url": chosen.url},
            started_at=container.started_at,
        )

    def clear(self, ctx: FaultContext) -> bool:
        """Restore the default URLs, also when the fault was injected from another checkout."""
        was_active = False
        for service in SERVICES:
            ctx.runtime_env.unset(_compose_variable(service))
            if ctx.compose.is_outdated(service, {REDIS_URL}):
                ctx.compose.recreate(service, changing=MANAGED_SETTINGS)
                was_active = True
        return was_active
