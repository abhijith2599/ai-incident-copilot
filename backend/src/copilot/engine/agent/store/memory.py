"""Runs in memory, for tests and replay. It refuses whatever the database would refuse."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from copilot.engine.agent.contracts import Evidence, RunReport, RunRequest, RunStatus, RunStop
from copilot.engine.agent.errors import RunEndedElsewhereError
from copilot.engine.agent.store.rules import EXISTS, check_end, check_evidence
from copilot.engine.llm_gateway.contracts import Route


@dataclass
class StoredRun:
    """What is kept of a run."""

    request: RunRequest
    models: tuple[str, ...]
    status: RunStatus = RunStatus.RUNNING
    report: RunReport | None = None
    stop: RunStop | None = None
    evidence: list[Evidence] = field(default_factory=list)


class InMemoryRunStore:
    """A `RunStore`. Every method changes its state without yielding, so parallel runs cannot mix."""

    def __init__(self) -> None:
        """Start empty."""
        self._runs: dict[UUID, StoredRun] = {}

    async def start(self, request: RunRequest, route: Route) -> None:
        """See `RunStore.start`."""
        if request.run_id in self._runs:
            raise ValueError(EXISTS)
        self._runs[request.run_id] = StoredRun(request=request, models=route.models)

    async def add_evidence(self, run_id: UUID, items: Sequence[Evidence]) -> None:
        """See `RunStore.add_evidence`."""
        run = self._running(run_id)
        check_evidence(items)
        known = {item.evidence_id for item in run.evidence}
        for item in items:
            if item.evidence_id not in known:
                known.add(item.evidence_id)
                run.evidence.append(item.model_copy(deep=True))

    async def finish(
        self, run_id: UUID, status: RunStatus, *, report: RunReport | None = None, stop: RunStop | None = None
    ) -> None:
        """See `RunStore.finish`."""
        check_end(status, report, stop)
        run = self._running(run_id)
        run.status, run.report, run.stop = status, report, stop

    def has(self, run_id: UUID) -> bool:
        """Whether this run was started."""
        return run_id in self._runs

    def get(self, run_id: UUID) -> StoredRun:
        """The run; raise `KeyError` if it was never started."""
        return self._runs[run_id]

    def entries(self) -> list[StoredRun]:
        """Every run in the order of their start."""
        return list(self._runs.values())

    def _running(self, run_id: UUID) -> StoredRun:
        run = self._runs.get(run_id)
        if run is None or run.status is not RunStatus.RUNNING:
            raise RunEndedElsewhereError
        return run
