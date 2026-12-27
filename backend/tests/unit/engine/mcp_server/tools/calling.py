"""Call a tool the way the server does: raw arguments in, JSON out."""

import json
from collections.abc import Set as AbstractSet
from typing import Any

from copilot.engine.mcp_server.contracts import CATALOGUE, ToolName
from copilot.engine.mcp_server.tools import run_tool
from copilot.engine.telemetry import TelemetryProvider

START, END = "2026-12-01T10:00:00Z", "2026-12-01T10:30:00Z"
WINDOW = {"start": START, "end": END}
TRACE_ID = "3" * 32
COMMIT = "b2b2b2b"
# One valid call of every tool on the small incident of the provider contract tests.
CALLS: dict[ToolName, dict[str, Any]] = {
    ToolName.LOG_ERRORS: {"service": "payments", "level": "WARN", **WINDOW},
    ToolName.ERROR_SIGNATURES: {"service": "payments", **WINDOW},
    ToolName.ERROR_RATE: {"service": "gateway", **WINDOW},
    ToolName.LATENCY_P95: {"service": "gateway", **WINDOW},
    ToolName.CPU_CORES: {"service": "gateway", **WINDOW},
    ToolName.DB_CONNECTIONS: {"service": "gateway", **WINDOW},
    ToolName.CONTAINER_RESTARTS: {"service": "payments", **WINDOW},
    ToolName.SLOW_TRACES: {"service": "orders", **WINDOW},
    ToolName.GET_TRACE: {"trace_id": TRACE_ID},
    ToolName.SERVICE_GRAPH: WINDOW,
    ToolName.RECENT_DEPLOYS: WINDOW,
    ToolName.DIFF: {"service": "payments", "commit": COMMIT},
}


async def text_of(
    provider: TelemetryProvider,
    tool: ToolName,
    services: AbstractSet[str] | None = None,
    **arguments: Any,
) -> str:
    checked = CATALOGUE[tool].model_validate({**CALLS[tool], **arguments})
    allowed = provider.services if services is None else services
    return (await run_tool(provider, tool, checked, allowed)).to_json()


async def ask(
    provider: TelemetryProvider,
    tool: ToolName,
    services: AbstractSet[str] | None = None,
    **arguments: Any,
) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads(await text_of(provider, tool, services, **arguments))
    return answer
