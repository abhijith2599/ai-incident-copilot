"""Stand-ins for the network, the quota store and the clock."""

from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from copilot.engine.llm_gateway.contracts import (
    ChatRequest,
    ChatResponse,
    DayExhausted,
    ModelQuota,
    Reservation,
    RetryAt,
)
from copilot.engine.llm_gateway.failures import CallFailure
from copilot.engine.llm_gateway.registry import ModelSpec, Provider, Registry

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
MIDNIGHT = datetime(2026, 12, 31, 8, 0, tzinfo=UTC)
ALL_PROVIDERS = frozenset(Provider)


def model(name: str, provider: str = "gemini", **changes: Any) -> ModelSpec:
    zone = "America/Los_Angeles" if provider == "gemini" else "UTC"
    limits = {"reset_tz": zone, "rpm": 15, "rpd": 500, "verified_on": "2026-12-21", "source": "console"}
    values: dict[str, Any] = {
        "name": name,
        "provider": provider,
        "model_id": f"vendor/{name}",
        "tier": "strong",
        "limits": limits,
        "max_input_tokens_per_call": 1000,
        "max_output_tokens": 50,
        "json_schema": True,
        "tools": True,
    }
    return ModelSpec.model_validate(values | changes)


def registry(*models: ModelSpec) -> Registry:
    specs = list(models) or [model("model-a"), model("model-b", "groq")]
    return Registry(models=specs, accounts={p: f"{p.value}-main" for p in Provider})


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class ScriptedSender:
    """Gives the outcomes in order; the last one repeats."""

    def __init__(
        self,
        *outcomes: ChatResponse | CallFailure,
        clock: FakeClock,
        takes_s: float = 0,
        keys: Iterable[Provider] = ALL_PROVIDERS,
    ) -> None:
        self.outcomes = deque(outcomes)
        self.sent: list[tuple[str, ChatRequest]] = []
        self.timeouts: list[float] = []
        self._clock, self._takes_s, self._keys = clock, takes_s, frozenset(keys)

    @property
    def models(self) -> list[str]:
        return [name for name, _ in self.sent]

    def has_key(self, provider: Provider) -> bool:
        return provider in self._keys

    async def send(
        self, spec: ModelSpec, request: ChatRequest, *, timeout_s: float
    ) -> ChatResponse | CallFailure:
        self.sent.append((spec.name, request))
        self.timeouts.append(timeout_s)
        self._clock.now += self._takes_s
        return self.outcomes.popleft() if len(self.outcomes) > 1 else self.outcomes[0]


class MemoryQuotas:
    """Keeps blocks on the fake clock and counts nothing else."""

    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self.reserved: list[tuple[str, int]] = []
        self.settled: list[int] = []
        self.blocks: list[tuple[str, float | None]] = []
        self._until: dict[str, float] = {}
        self._exhausted: set[str] = set()

    async def reserve(self, quota: ModelQuota, tokens: int) -> Reservation | RetryAt | DayExhausted:
        name = quota.model_id
        if name in self._exhausted:
            return DayExhausted(until=MIDNIGHT)
        wait_s = self._until.get(name, 0) - self._clock.now
        if wait_s > 0:
            return RetryAt(at=NOW + timedelta(seconds=self._until[name]), wait_s=wait_s)
        self.reserved.append((name, tokens))
        return Reservation(id=uuid4(), tokens=tokens)

    async def settle(self, reservation_id: UUID, tokens: int) -> None:
        self.settled.append(tokens)

    async def block(self, quota: ModelQuota, *, wait_s: float | None) -> None:
        self.blocks.append((quota.model_id, wait_s))
        if wait_s is None:
            self._exhausted.add(quota.model_id)
        else:
            self._until[quota.model_id] = self._clock.now + wait_s
