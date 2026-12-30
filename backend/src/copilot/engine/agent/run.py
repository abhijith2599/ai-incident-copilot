"""One run of the agent, from the alert to the stored report."""

import asyncio

import anyio

from copilot.core.errors import AppError
from copilot.core.messages import CoreMessages
from copilot.engine.agent.contracts import AgentDeps, RunReport, RunRequest, RunStatus, RunStop
from copilot.engine.agent.graph import run_graph
from copilot.engine.agent.report import INTERRUPTED
from copilot.engine.llm_gateway.errors import LlmDeferredError


async def run_agent(request: RunRequest, deps: AgentDeps) -> RunReport:
    """Diagnose one alert.

    A model answer that is unusable gives a report with the status `not_diagnosed`. Whatever else stops the
    run is stored as its status and raised again; an interrupted run is `deferred`.

    Raises:
        LlmDeferredError: No model could answer.
        StaleRecordingError: A replay does not match its recording.
        ToolAccessError: The tool server cannot be used.
        ValueError: The route is pinned and the request is not, or the other way round; or the run exists.
    """
    if deps.route.pinned != request.pinned:
        raise ValueError("the request and the route disagree about a pinned model")
    await deps.store.start(request, deps.route)
    try:
        report = await run_graph(request, deps)
    except LlmDeferredError as error:
        stop = RunStop(code=error.reason.value, retry_at=error.retry_at)
        await _end(request, deps, RunStatus.DEFERRED, stop)
        raise
    except asyncio.CancelledError:
        await _end(request, deps, RunStatus.DEFERRED, RunStop(code=INTERRUPTED))
        raise
    except Exception as error:
        code = error.code if isinstance(error, AppError) else CoreMessages.INTERNAL_ERROR.code
        await _end(request, deps, RunStatus.FAILED, RunStop(code=code))
        raise
    await deps.store.finish(request.run_id, report.status, report=report)
    return report


async def _end(request: RunRequest, deps: AgentDeps, status: RunStatus, stop: RunStop) -> None:
    # Shielded: an interrupted run would otherwise stay `running` for ever.
    with anyio.CancelScope(shield=True):
        await deps.store.finish(request.run_id, status, stop=stop)
