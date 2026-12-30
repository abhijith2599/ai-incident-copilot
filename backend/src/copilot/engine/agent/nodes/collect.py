"""`triage` and `gather`: evidence that code collects."""

from collections.abc import Sequence
from typing import Final

from langgraph.runtime import Runtime

from copilot.engine.agent.call_plan import (
    from_answer,
    metric_calls,
    service_calls,
    slow_requests,
    triage_calls,
)
from copilot.engine.agent.compression.answers import SlowTracesView
from copilot.engine.agent.contracts import AgentDeps, Evidence, RunRequest, ToolFailure, ToolRequest
from copilot.engine.agent.errors import NoOverviewError
from copilot.engine.agent.overview import Overview, answers_of
from copilot.engine.agent.state import RunState, StateUpdate
from copilot.engine.agent.suspicion import select_services
from copilot.engine.mcp_server.contracts import ToolName

MAX_CPU_QUESTIONS: Final = 2


async def triage(state: RunState, runtime: Runtime[AgentDeps]) -> StateUpdate:
    """Get the overview and plan the calls that follow from it.

    Raises:
        NoOverviewError: No call had an answer, so there is nothing that a model could judge.
    """
    run, deps = state["request"], runtime.context
    results = await _ask(run, deps, triage_calls(run))
    if not any(isinstance(item, Evidence) and item.status == "ok" for item in results):
        raise NoOverviewError
    overview = Overview.of(run.alert, results)
    selection = select_services(overview, deps.services)
    planned = _follow_up(run, overview, selection.chosen)
    return {"results": results, "planned": planned, "skipped": selection.skipped}


async def gather(state: RunState, runtime: Runtime[AgentDeps]) -> StateUpdate:
    """Make the planned calls, and look into the slowest request that they find."""
    run, deps = state["request"], runtime.context
    results = await _ask(run, deps, state["planned"])
    results += await _ask(run, deps, _slowest_request(results))
    return {"results": results, "planned": ()}


def _follow_up(run: RunRequest, overview: Overview, services: Sequence[str]) -> tuple[ToolRequest, ...]:
    """Every service, the slow or failing requests, the changes, and two metrics where the graph points."""
    diffs = [
        from_answer(ToolName.DIFF, {"service": deploy.service, "commit": deploy.commit})
        for deploy in overview.deploys_to_read(services)
    ]
    return (
        *service_calls(run, services),
        slow_requests(run),
        *(diff for diff in diffs if diff),
        *metric_calls(run, ToolName.DB_CONNECTIONS, overview.databases_to_read(services)),
        *metric_calls(run, ToolName.CPU_CORES, overview.slower_by_themselves(services)[:MAX_CPU_QUESTIONS]),
    )


def _slowest_request(results: Sequence[Evidence | ToolFailure]) -> tuple[ToolRequest, ...]:
    """The steps of the first request of a planned list; the model asks for its own."""
    for answer in answers_of(results, SlowTracesView):
        if answer.view.traces and not answer.item.request.asked_by_model:
            trace = from_answer(ToolName.GET_TRACE, {"trace_id": answer.view.traces[0].trace_id})
            return (trace,) if trace else ()
    return ()


async def _ask(
    run: RunRequest, deps: AgentDeps, requests: Sequence[ToolRequest]
) -> list[Evidence | ToolFailure]:
    if not requests:
        return []
    results = await deps.tools.call_many(requests)
    await deps.store.add_evidence(run.run_id, [item for item in results if isinstance(item, Evidence)])
    return results
