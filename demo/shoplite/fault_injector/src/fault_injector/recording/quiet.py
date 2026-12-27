"""Whether a snapshot taken now would contain nothing but normal traffic."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from fault_injector.faults.base import FaultContext
from fault_injector.injector import Workspace
from fault_injector.recording.telemetry import MAX_GAP_S, Telemetry

QUIET: Final = timedelta(minutes=20)
# Twice the p95 of an idle laptop (docs/benchmarks/shoplite-baseline.md).
MAX_BASELINE_P95_MS: Final = 144.0


@dataclass(frozen=True)
class QuietCheck:
    """Looks back over the last minutes: any fault, restart or pause in the load must have left the window."""

    workspace: Workspace
    ctx: FaultContext
    telemetry: Telemetry
    load_container: Callable[[], str | None]

    def problems(self) -> list[str]:
        """Return why a recording cannot start yet."""
        now = self.ctx.now()
        start = now - QUIET
        if self.load_container() is None:
            return ["Locust is not running"]
        try:
            unready = [f"{problem} is down" for problem in self.ctx.stack.readiness_problems()]
            return [*unready, *self._changes(start), *self._traffic(start, now)]
        except InjectorError as exc:
            return [str(exc)]

    def baseline_p95_ms(self) -> float:
        """Return the checkout p95 of the last minutes."""
        now = self.ctx.now()
        return self.telemetry.checkout_p95_ms(now - QUIET, now)

    def _changes(self, start: datetime) -> list[str]:
        found = []
        recovered = self.workspace.recovered_at
        if recovered.exists() and datetime.fromisoformat(recovered.read_text(encoding="utf-8")) > start:
            found.append("the last recovery is too recent")
        for service in Service:
            container = self.ctx.compose.container(service)
            if container is None or container.started_at > start:
                found.append(f"{service} started too recently")
        return found

    def _traffic(self, start: datetime, now: datetime) -> list[str]:
        found = [f"{name} fired recently" for name in self.telemetry.alerts_since(start, now)]
        p95 = self.baseline_p95_ms()
        if p95 > MAX_BASELINE_P95_MS:
            found.append(f"checkouts are slow without a fault (p95 {p95:.0f} ms)")
        silence = self.telemetry.longest_silence_s(start, now)
        if silence >= MAX_GAP_S:
            found.append(f"no gateway request for about {silence:.0f} s")
        return found
