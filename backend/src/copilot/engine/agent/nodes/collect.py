"""`triage` and `gather`: evidence that code collects."""

import json
from collections.abc import Iterable, Sequence

from langgraph.runtime import Runtime

from copilot.engine.agent.call_plan import service_calls, triage_calls
from copilot.engine.agent.contracts import AgentDeps, Evidence, RunRequest, ToolFailure, ToolRequest
from copilot.engine.agent.state import RunState, StateUpdate
from copilot.engine.mcp_server.contracts import ToolName


async def triage(state: RunState, runtime: Runtime[AgentDeps]) -> StateUpdate:
    """Get the overview and plan the calls for every service in it."""
    run = state["request"]
    results = await _ask(run, runtime.context, triage_calls(run))
    services = {run.alert.service} | _services(results)
    return {"results": results, "planned": service_calls(run, sorted(services))}


async def gather(state: RunState, runtime: Runtime[AgentDeps]) -> StateUpdate:
    """Make the planned calls."""
    results = await _ask(state["request"], runtime.context, state["planned"])
    return {"results": results, "planned": ()}


async def _ask(
    run: RunRequest, deps: AgentDeps, requests: Sequence[ToolRequest]
) -> list[Evidence | ToolFailure]:
    results = await deps.tools.call_many(requests)
    await deps.store.add_evidence(run.run_id, [item for item in results if isinstance(item, Evidence)])
    return results


def _services(results: Iterable[Evidence | ToolFailure]) -> set[str]:
    """Both ends of every call in the service graph."""
    names: set[str] = set()
    for item in results:
        if isinstance(item, Evidence) and item.request.tool is ToolName.SERVICE_GRAPH:
            for edge in json.loads(item.text).get("edges", []):
                names |= {edge["caller"], edge.get("callee", edge["caller"])}
    return names
