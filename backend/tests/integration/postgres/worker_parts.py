"""A worker on the real tables, with a small Prometheus, a scripted model and simple options."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.core.database_logins import DatabaseLogin
from copilot.core.db import Database
from copilot.engine.actions import (
    PROPOSAL_LIFETIME,
    Action,
    ActionType,
    NewProposals,
    Option,
    Proposal,
    ProposalContent,
    Scan,
    seal,
)
from copilot.engine.actions.models import ActionProposalRow
from copilot.engine.agent.contracts import AgentDeps, RunReport, RunRequest
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from copilot.engine.telemetry.health import HealthState, RouteHealth, RouteTraffic
from copilot.engine.telemetry.sources.errors import source_error
from copilot.engine.telemetry.sources.prometheus import FiringAlert
from copilot.engine.telemetry.sources.timestamps import utc_now
from copilot.worker.parts import Offer, Results, WorkerParts
from copilot.worker.taking import claim, sweep
from copilot.worker.working import work_on
from tests.integration.postgres.workflow_parts import RowEventLog, Workflow
from tests.unit.engine.agent.parts import QuietTools, ScriptedChat, deps, diagnosis

ROUTE = Route(tier="strong", models=("model-a",), pinned=False)
NO_ACTION = Option(action=Action(type=ActionType.NO_ACTION))
RESTART = Option(
    action=Action(type=ActionType.RESTART_SERVICE, service="orders", from_commit="a" * 40), recommended=True
)


class RowProposals:
    """The part of a `ProposalStore` that the worker needs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def propose(self, new: NewProposals) -> tuple[Proposal, ...]:
        shared = new.model_dump(exclude={"options", "health", "scan"})
        proposals = []
        for position, option in enumerate(new.options, 1):
            action = {"action": option.action, "recommended": option.recommended, "health": new.health}
            times = {"expires_at": utc_now() + PROPOSAL_LIFETIME - timedelta(seconds=5)}
            proposal = seal(ProposalContent(id=uuid4(), **shared, **action, **times))
            body = proposal.model_dump(mode="json", include={"action", "health", "scan"})
            columns = proposal.model_dump(
                exclude={"action", "health", "scan", "later_releases", "restored_value"}
            )
            row = insert(ActionProposalRow).values(**columns, position=position, body=body)
            await self._session.execute(row)
            proposals.append(proposal)
        return tuple(proposals)


class Prometheus:
    """Alerts that fire since a time, by service and name."""

    def __init__(self) -> None:
        self.since: dict[tuple[str, str], datetime] = {}
        self.is_down = False
        self.on_look: Callable[[], Awaitable[None]] | None = None
        self.looks = 0

    def fires(self, name: str, since: datetime, service: str = "gateway") -> None:
        self.since[service, name] = since

    async def firing(self, start: datetime, end: datetime) -> list[FiringAlert]:
        self.looks += 1
        if self.on_look is not None:
            await self.on_look()
        if self.is_down:
            raise source_error("prometheus", "ConnectError")
        step = timedelta(seconds=15)
        times = [start + step * number for number in range((end - start) // step + 1)]
        return [
            FiringAlert({"alertname": name, "service": service}, [at for at in times if at >= since])
            for (service, name), since in self.since.items()
        ]


@dataclass
class ShopHealth:
    state: HealthState = HealthState.UNHEALTHY
    looks: int = 0

    async def worst_route(self, since: datetime) -> RouteHealth:
        self.looks += 1
        worst = RouteTraffic(route="/checkout", requests=40, error_share=0, median_s=0.1)
        measured = None if self.state is HealthState.UNAVAILABLE else worst
        return RouteHealth(state=self.state, since=since, until=utc_now(), worst=measured)


class Model(ScriptedChat):
    """Says that there is not enough evidence, at once or when it is let go."""

    def __init__(self) -> None:
        super().__init__()
        self.may_answer = asyncio.Event()
        self.may_answer.set()
        self.was_asked = asyncio.Event()
        self.at_once = self.most_at_once = 0

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        self.at_once += 1
        self.most_at_once = max(self.most_at_once, self.at_once)
        self.was_asked.set()
        try:
            await self.may_answer.wait()
        finally:
            self.at_once -= 1
        self._scripts.append(lambda _: diagnosis())
        return await super().complete(key, request)


async def offer(_: UUID, __: RunReport, ___: Results) -> Offer:
    return Offer((RESTART, NO_ACTION), Scan())


@dataclass
class Shop:
    """The world around the worker."""

    workflow: Workflow
    database: Database
    prometheus: Prometheus = field(default_factory=Prometheus)
    health: ShopHealth = field(default_factory=ShopHealth)
    model: Model = field(default_factory=Model)
    requests: list[RunRequest] = field(default_factory=list)
    changes: dict[str, Any] = field(default_factory=dict)

    @classmethod
    async def open(cls, workflow: Workflow) -> "Shop":
        return cls(workflow, await workflow.login(DatabaseLogin.WORKER))

    @property
    def parts(self) -> WorkerParts:
        values: dict[str, Any] = {
            "sessions": self.database.sessions,
            "events": RowEventLog,
            "proposals": RowProposals,
            "alerts": self.prometheus,
            "health": self.health,
            "open_run": self.open_run,
            "make_offer": offer,
            "cooldown": timedelta(minutes=10),
            "max_runs_per_day": 20,
        }
        return WorkerParts(**(values | self.changes))

    @asynccontextmanager
    async def open_run(self, request: RunRequest) -> AsyncIterator[AgentDeps]:
        self.requests.append(request)
        yield deps(self.model, QuietTools(), PostgresRunStore(self.database.sessions), route=ROUTE)

    async def firing_job(self, service: str = "gateway", **changes: Any) -> UUID:
        """A waiting job whose alert Prometheus knows."""
        new = await self.workflow.new_job(service, **changes)
        self.prometheus.fires("GatewayHighErrorRate", new.alert.starts_at, service)
        return await self.workflow.enqueue(new)

    async def work(self, stop: asyncio.Event | None = None, name: str = "one") -> bool:
        """One round of the worker; whether there was a job."""
        await sweep(self.parts)
        claimed = await claim(self.parts, name)
        if claimed is not None:
            await work_on(self.parts, claimed, stop or asyncio.Event())
        return claimed is not None

    async def proposals(self) -> Sequence[ActionProposalRow]:
        async with self.workflow.owner.sessions() as session:
            ordered = select(ActionProposalRow).order_by(ActionProposalRow.position)
            return (await session.scalars(ordered)).all()
