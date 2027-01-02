"""What the worker needs from others. The process fills it in `wiring`, tests with small fakes."""

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from copilot.engine.actions import Option, ProposalStore, Scan
from copilot.engine.agent.contracts import AgentDeps, Evidence, RunReport, RunRequest, ToolFailure
from copilot.engine.incidents import EventLog
from copilot.engine.telemetry.health import Health
from copilot.engine.telemetry.sources.prometheus import FiringAlert
from copilot.engine.telemetry.sources.timestamps import utc_now
from copilot.engine.tracing import LangfuseSink


class FiringAlerts(Protocol):
    """`PrometheusSource`."""

    async def firing(self, start: datetime, end: datetime) -> list[FiringAlert]:
        """Every alert that fired from `start` to `end`. Raises `TelemetrySourceError`."""
        ...


@dataclass(frozen=True, slots=True)
class Offer:
    """What a person can choose from after a run, and the detector's mark on its evidence."""

    options: tuple[Option, ...]
    scan: Scan


type Results = Sequence[Evidence | ToolFailure]
# The options of a run. It may fail: the report is stored all the same.
type MakeOffer = Callable[[UUID, RunReport, Results], Awaitable[Offer]]


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkerParts:
    """One set per process."""

    sessions: async_sessionmaker[AsyncSession]
    events: Callable[[AsyncSession], EventLog]
    proposals: Callable[[AsyncSession], ProposalStore]
    alerts: FiringAlerts
    health: Health
    open_run: Callable[[RunRequest], AbstractAsyncContextManager[AgentDeps]]
    make_offer: MakeOffer
    cooldown: timedelta
    max_runs_per_day: int
    clock: Callable[[], datetime] = utc_now
    traces: LangfuseSink | None = None  # None without its keys
