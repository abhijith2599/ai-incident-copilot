"""What every fault provides, and what it may act on."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from fault_injector.compose import ComposeRunner
from fault_injector.constants import FaultId
from fault_injector.runtime_env import RuntimeEnv
from fault_injector.stack import Stack
from fault_injector.toxiproxy import ToxiproxyClient


@dataclass(frozen=True)
class FaultContext:
    """The collaborators of a fault."""

    compose: ComposeRunner
    toxiproxy: ToxiproxyClient
    runtime_env: RuntimeEnv
    stack: Stack
    now: Callable[[], datetime]


@dataclass(frozen=True)
class InjectionResult:
    """The answer to the incident, and the moment the fault took effect."""

    root_cause_service: str
    root_cause: str
    expected_action: dict[str, str]
    params: dict[str, str | int]
    started_at: datetime


class Fault(Protocol):
    """A fault with numbered variations."""

    @property
    def fault_id(self) -> FaultId:
        """The id written to ground truth."""
        ...

    @property
    def variations(self) -> Mapping[int, object]:
        """The variations by number."""
        ...

    def inject(self, ctx: FaultContext, variation: int) -> InjectionResult:
        """Apply the fault and return once it is in effect."""
        ...

    def clear(self, ctx: FaultContext) -> None:
        """Undo the fault; safe when it is not active or was only half applied."""
        ...
