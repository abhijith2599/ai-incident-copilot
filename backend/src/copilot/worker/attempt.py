"""One attempt of a job, up to everything that has to be stored about it."""

import asyncio
from dataclasses import dataclass, replace
from typing import Final

from copilot.core.db import transaction
from copilot.core.errors import AppError
from copilot.core.logging import get_logger
from copilot.core.messages import CoreMessages
from copilot.engine.actions import NewProposals
from copilot.engine.agent.contracts import AlertFacts, RunReport, RunRequest, RunStatus, RunStop
from copilot.engine.agent.report import INTERRUPTED
from copilot.engine.agent.run import run_agent
from copilot.engine.incidents import Job, JobEnd, JobStatus, JobTrigger
from copilot.engine.mcp_server.contracts import LIVE_SCOPE
from copilot.engine.telemetry.sources import TelemetrySourceError
from copilot.worker.confirm import confirmed_alert
from copilot.worker.constants import (
    COOLDOWN,
    DATA_LAG,
    LOOK_BACK,
    NO_PROMETHEUS,
    NOT_CONFIRMED,
    OFFER_SECONDS,
    OVER_CAP,
)
from copilot.worker.held_run import HeldRunStore, KeptTools, RunEnd
from copilot.worker.parts import WorkerParts
from copilot.worker.queries import is_cooling_down, known_alerts, runs_of_a_day

_INTERRUPTED: Final = RunEnd(RunStatus.DEFERRED, stop=RunStop(code=INTERRUPTED))
log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AttemptEnd:
    """What the worker stores in one transaction."""

    job: JobEnd
    run: RunEnd | None = None  # for the run, if one was stored
    proposals: NewProposals | None = None
    unconfirmed: int | None = None  # so many alerts were looked at, and none was firing


class Attempt:
    """Confirms the alert, runs the agent and works out the options. Ends the run in memory only."""

    def __init__(self, parts: WorkerParts, job: Job) -> None:
        """Prepare; nothing happens before `run`."""
        self._parts, self._job = parts, job
        self._store: HeldRunStore | None = None

    async def run(self) -> AttemptEnd:
        """Do it all. Errors of a run are its end; a lost database before the run is raised.

        Raises:
            DatabaseLostError: Nothing was started. The job can be given back.
        """
        async with transaction(self._parts.sessions) as session:
            known = await known_alerts(session, self._job.incident_id)
        try:
            alert = await confirmed_alert(self._parts, known, self._job.alert)
        except TelemetrySourceError:
            return self._skipped(NO_PROMETHEUS)
        if alert is None:
            return replace(self._skipped(NOT_CONFIRMED), unconfirmed=len(known))
        if (reason := await self._over_a_limit(alert)) is not None:
            return self._skipped(reason)
        return await self._ask_the_agent(alert)

    @property
    def has_report(self) -> bool:
        """Whether the models have done their part."""
        return self._store is not None and self._store.end is not None and self._store.end.report is not None

    def without_options(self) -> AttemptEnd:
        """The end when there is a report and no time for more."""
        return AttemptEnd(JobEnd(status=JobStatus.DONE), self._store.end if self._store else None)

    def stopped(self) -> RunEnd:
        """The end of a run that was cancelled."""
        held = self._store.end if self._store else None
        return _INTERRUPTED if held is None or self.has_report else held

    def _skipped(self, code: str) -> AttemptEnd:
        # The attempt before may have asked a model, and such a job is never called skipped.
        status = JobStatus.SKIPPED if self._job.attempt == 1 else JobStatus.FAILED
        return AttemptEnd(JobEnd(status=status, code=code))

    async def _over_a_limit(self, alert: AlertFacts) -> str | None:
        parts, job = self._parts, self._job
        async with transaction(parts.sessions) as session:
            is_automatic = job.trigger is JobTrigger.ALERT
            if is_automatic and await is_cooling_down(session, job, alert.name, parts.cooldown):
                return COOLDOWN
            return OVER_CAP if await runs_of_a_day(session) >= parts.max_runs_per_day else None

    async def _ask_the_agent(self, alert: AlertFacts) -> AttemptEnd:
        request = RunRequest(
            run_id=self._job.run_id,
            alert=alert,
            scope=LIVE_SCOPE,
            as_of=self._parts.clock() - DATA_LAG,
            pinned=False,
        )
        try:
            async with self._parts.open_run(request) as deps:
                self._store, tools = HeldRunStore(deps.store), KeptTools(deps.tools)
                report = await run_agent(request, replace(deps, store=self._store, tools=tools))
        except Exception as error:  # its text can hold anything, so only its code or kind is kept
            code = error.code if isinstance(error, AppError) else CoreMessages.INTERNAL_ERROR.code
            log.error("run_without_report", code=code, error=type(error).__name__)
            return self._failed(code)
        proposals = await self._proposals(request, report, tools)
        return AttemptEnd(JobEnd(status=JobStatus.DONE), self._store.end, proposals)

    def _failed(self, code: str) -> AttemptEnd:
        end = self._store.end if self._store else None
        if end is None or end.stop is None:
            end = RunEnd(RunStatus.FAILED, stop=RunStop(code=code))
        code = end.stop.code if end.stop else code  # such as the limit behind a deferred run
        return AttemptEnd(JobEnd(status=JobStatus.FAILED, code=code), end)

    async def _proposals(
        self, request: RunRequest, report: RunReport, tools: KeptTools
    ) -> NewProposals | None:
        """The options; None if they cannot be worked out, because the report is worth storing alone."""
        parts = self._parts
        try:
            async with asyncio.timeout(OFFER_SECONDS):
                offer = await parts.make_offer(request.run_id, report, tools.results)
                health = await parts.health.worst_route(parts.clock() - LOOK_BACK)
            return NewProposals(
                incident_id=self._job.incident_id,
                run_id=request.run_id,
                as_of=request.as_of,
                options=offer.options,
                health=health,
                scan=offer.scan,
            )
        except Exception as error:
            log.error("no_options", error=type(error).__name__)
            return None
