"""Keeps the end of a run and the answers of its tools until the worker stores everything at once."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from copilot.engine.agent.contracts import (
    Evidence,
    EvidenceTools,
    RunReport,
    RunRequest,
    RunStatus,
    RunStop,
    RunStore,
    ToolFailure,
    ToolRequest,
)
from copilot.engine.agent.store.rules import check_end
from copilot.engine.llm_gateway.contracts import Route


@dataclass(frozen=True, slots=True)
class RunEnd:
    """What `RunStore.finish` was given."""

    status: RunStatus
    report: RunReport | None = None
    stop: RunStop | None = None


@dataclass(slots=True)
class HeldRunStore:
    """A `RunStore` whose end stays in memory: it belongs into one transaction with the end of the job."""

    store: RunStore
    end: RunEnd | None = None

    async def start(self, request: RunRequest, route: Route) -> None:
        """See `RunStore.start`."""
        await self.store.start(request, route)

    async def add_evidence(self, run_id: UUID, items: Sequence[Evidence]) -> None:
        """See `RunStore.add_evidence`."""
        await self.store.add_evidence(run_id, items)

    async def finish(
        self, run_id: UUID, status: RunStatus, *, report: RunReport | None = None, stop: RunStop | None = None
    ) -> None:
        """Remember the end; raise `ValueError` for one that the database would refuse."""
        check_end(status, report, stop)
        self.end = RunEnd(status, report, stop)


@dataclass(slots=True)
class KeptTools:
    """The tools of a run, which remember every result: failed calls are stored nowhere else."""

    tools: EvidenceTools
    results: list[Evidence | ToolFailure] = field(default_factory=list)

    async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
        """See `EvidenceTools.call_many`."""
        results = await self.tools.call_many(requests)
        self.results += results
        return results
