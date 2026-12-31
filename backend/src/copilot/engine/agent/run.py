"""One run of the agent, from the alert to the stored report."""

import asyncio
from collections.abc import Coroutine
from typing import Any, Final

from copilot.core.errors import AppError, DatabaseLostError
from copilot.core.logging import get_logger
from copilot.core.messages import CoreMessages
from copilot.engine.agent.contracts import AgentDeps, RunReport, RunRequest, RunStatus, RunStop
from copilot.engine.agent.errors import (
    RunEndedElsewhereError,
    RunNotStoredError,
    RunTimeoutError,
    ToolAccessError,
)
from copilot.engine.agent.graph import Progress, run_graph
from copilot.engine.agent.report import INTERRUPTED
from copilot.engine.llm_gateway.errors import LlmDeferredError

_STORE_SECONDS: Final = 30.0
log = get_logger(__name__)


async def run_agent(request: RunRequest, deps: AgentDeps) -> RunReport:
    """Diagnose one alert.

    A model answer that is unusable gives a report with the status `not_diagnosed`. A run with failover keeps
    its first diagnosis when the second round cannot be finished. Whatever else stops the run is stored as its
    status and raised again; an interrupted run is `deferred`.

    Raises:
        DatabaseLostError: The store failed before there was a diagnosis to show.
        LlmDeferredError: No model could answer.
        NoOverviewError: The tools know nothing about the time of the alert.
        RunEndedElsewhereError: Another process ended the run before there was a diagnosis to show.
        RunNotStoredError: The report is in the error, but not in the store.
        RunTimeoutError: The run took longer than `deps.max_seconds`.
        StaleRecordingError: A replay does not match its recording.
        ToolAccessError: The tool server cannot be used.
        ValueError: The route is pinned and the request is not, or the other way round; or the run exists.
    """
    if deps.route.pinned != request.pinned:
        raise ValueError("the request and the route disagree about a pinned model")
    await _start(request, deps)
    try:
        report = await _diagnose(request, deps)
    except asyncio.CancelledError:
        await _stop(request, deps, RunStatus.DEFERRED, RunStop(code=INTERRUPTED))
        raise
    except Exception as error:
        await _stop(request, deps, *_ending(error))
        raise
    try:
        await _to_the_end(deps.store.finish(request.run_id, report.status, report=report))
    except Exception as error:  # whatever is wrong with the store, the report must not be lost
        log.error("run_not_stored", run_id=str(request.run_id), error=type(error).__name__)
        # The store may only have refused this report. A run that is over must not stay `running`.
        await _stop(request, deps, RunStatus.FAILED, RunStop(code=RunNotStoredError.message.code))
        raise RunNotStoredError(request.run_id, report) from None
    return report


async def _start(request: RunRequest, deps: AgentDeps) -> None:
    try:
        await _to_the_end(deps.store.start(request, deps.route))
    except asyncio.CancelledError:  # raised only once the run is stored
        await _stop(request, deps, RunStatus.DEFERRED, RunStop(code=INTERRUPTED))
        raise


async def _diagnose(request: RunRequest, deps: AgentDeps) -> RunReport:
    """Run the graph. When only its second round cannot be finished, the first diagnosis is still an answer.

    Not for a pinned run: that is a measurement, and half a run would count as a whole one.
    """
    progress = Progress()
    try:
        return await _within_time(request, deps, progress)
    except (
        DatabaseLostError,
        LlmDeferredError,
        RunEndedElsewhereError,
        RunTimeoutError,
        ToolAccessError,
    ) as error:
        _, stop = _ending(error)
        report = None if request.pinned else progress.first_diagnosis(stop.code)
        if report is None:
            raise
        log.warning("second_round_not_finished", reason=stop.code)
        return report


async def _within_time(request: RunRequest, deps: AgentDeps, progress: Progress) -> RunReport:
    try:
        async with asyncio.timeout(deps.max_seconds) as limit:
            return await run_graph(request, deps, progress)
    except TimeoutError:
        if limit.expired():
            raise RunTimeoutError from None
        raise


def _ending(error: Exception) -> tuple[RunStatus, RunStop]:
    if isinstance(error, LlmDeferredError):
        return RunStatus.DEFERRED, RunStop(code=error.reason.value, retry_at=error.retry_at)
    if isinstance(error, RunTimeoutError):
        return RunStatus.DEFERRED, RunStop(code=error.code)
    code = error.code if isinstance(error, AppError) else CoreMessages.INTERNAL_ERROR.code
    return RunStatus.FAILED, RunStop(code=code)


async def _stop(request: RunRequest, deps: AgentDeps, status: RunStatus, stop: RunStop) -> None:
    """Store why there is no report. The caller has an error to raise, which a broken store must not hide."""
    try:
        await _to_the_end(deps.store.finish(request.run_id, status, stop=stop))
    except Exception as error:
        log.error(
            "run_end_not_stored", run_id=str(request.run_id), status=status.value, error=type(error).__name__
        )


async def _to_the_end(work: Coroutine[Any, Any, None]) -> None:
    """Finish `work` although the run is cancelled meanwhile, however often, and raise the cancellation then.

    A task of its own, because a second Ctrl+C would end an `await` here like the first one did.
    """
    task = asyncio.create_task(_limited(work))
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as error:
            cancelled = error
    task.result()
    if cancelled is not None:
        raise cancelled


async def _limited(work: Coroutine[Any, Any, None]) -> None:
    try:
        async with asyncio.timeout(_STORE_SECONDS):
            await work
    except TimeoutError:
        raise DatabaseLostError from None
