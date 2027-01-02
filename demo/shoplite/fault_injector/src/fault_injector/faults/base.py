"""What every fault provides, and what it may act on."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from fault_injector.breaking import BreakingChanges
from fault_injector.constants import DecoyKind, FaultId, Symptom
from fault_injector.deployer import Deployer
from fault_injector.stack import Stack
from fault_injector.toxiproxy import ToxiproxyClient
from shop_control.compose import ComposeRunner
from shop_control.runtime_env import RuntimeEnv


@dataclass(frozen=True)
class FaultContext:
    """The collaborators of a fault."""

    compose: ComposeRunner
    toxiproxy: ToxiproxyClient
    runtime_env: RuntimeEnv
    stack: Stack
    deployer: Deployer
    breaking: BreakingChanges
    now: Callable[[], datetime]


@dataclass(frozen=True)
class InjectionResult:
    """The answer to the incident, and the moment the fault took effect."""

    root_cause_service: str
    root_cause: str
    expected_action: dict[str, str]
    accepted_categories: tuple[str, ...]
    params: dict[str, str | int]
    started_at: datetime


class Variation(Protocol):
    """One way to cause a fault."""

    @property
    def service(self) -> str:
        """The service at the root of the problem."""
        ...

    @property
    def symptom(self) -> Symptom:
        """What the alert reports."""
        ...

    @property
    def carries_text(self) -> bool:
        """Whether a checkout still reaches inventory, where its product number is logged."""
        ...

    @property
    def markers(self) -> tuple[str, ...]:
        """Texts that only this fault leaves in telemetry or diffs; they reveal leftovers."""
        ...


class Fault(Protocol):
    """A fault with numbered variations."""

    @property
    def fault_id(self) -> FaultId:
        """The id written to ground truth."""
        ...

    @property
    def variations(self) -> Mapping[int, Variation]:
        """The variations by number."""
        ...

    @property
    def looks_like(self) -> DecoyKind | None:
        """The harmless event with the same outward signs, if the fault shows any."""
        ...

    def inject(self, ctx: FaultContext, variation: int) -> InjectionResult:
        """Apply the fault and return once it is in effect."""
        ...

    def clear(self, ctx: FaultContext) -> bool:
        """Undo the fault and return whether it was active; safe when it is not, or only half applied."""
        ...
