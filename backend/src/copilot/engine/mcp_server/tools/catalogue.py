"""Runs a tool by name."""

from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from typing import Any, Final

from copilot.engine.mcp_server.contracts import ServiceWindowArgs, ToolArguments, ToolName
from copilot.engine.mcp_server.tools.answer import Answer
from copilot.engine.mcp_server.tools.diff import diff
from copilot.engine.mcp_server.tools.error_signatures import error_signatures
from copilot.engine.mcp_server.tools.get_trace import get_trace
from copilot.engine.mcp_server.tools.log_errors import log_errors
from copilot.engine.mcp_server.tools.metrics import container_restarts, metric
from copilot.engine.mcp_server.tools.recent_deploys import recent_deploys
from copilot.engine.mcp_server.tools.service_graph import service_graph
from copilot.engine.mcp_server.tools.slow_traces import slow_traces
from copilot.engine.telemetry.models import MetricName
from copilot.engine.telemetry.provider import TelemetryProvider

# Any: each tool takes its own argument model; `CheckedCall` guarantees that tool and arguments match.
_Tool = Callable[[TelemetryProvider, Any, AbstractSet[str]], Awaitable[Answer]]


def _metric_tool(name: MetricName) -> _Tool:
    async def tool(
        provider: TelemetryProvider, args: ServiceWindowArgs, services: AbstractSet[str]
    ) -> Answer:
        return await metric(provider, args, services, name)

    return tool


TOOLS: Final[Mapping[ToolName, _Tool]] = {
    ToolName.LOG_ERRORS: log_errors,
    ToolName.ERROR_SIGNATURES: error_signatures,
    ToolName.ERROR_RATE: _metric_tool(MetricName.ERROR_RATE),
    ToolName.LATENCY_P95: _metric_tool(MetricName.LATENCY_P95),
    ToolName.CPU_CORES: _metric_tool(MetricName.SATURATION),
    ToolName.DB_CONNECTIONS: _metric_tool(MetricName.DB_CONNECTIONS),
    ToolName.CONTAINER_RESTARTS: container_restarts,
    ToolName.SLOW_TRACES: slow_traces,
    ToolName.GET_TRACE: get_trace,
    ToolName.SERVICE_GRAPH: service_graph,
    ToolName.RECENT_DEPLOYS: recent_deploys,
    ToolName.DIFF: diff,
}


async def run_tool(
    provider: TelemetryProvider, tool: ToolName, arguments: ToolArguments, services: AbstractSet[str]
) -> Answer:
    """The answer of `tool`, which shows nothing of a service outside `services`."""
    return await TOOLS[tool](provider, arguments, services)
