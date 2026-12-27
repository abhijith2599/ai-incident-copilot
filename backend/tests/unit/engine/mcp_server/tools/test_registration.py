"""The tools on a real SDK server, with the access checks replaced by a fixed call."""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from copilot.engine.mcp_server.contracts import CATALOGUE, Caller, Role, ToolArguments, ToolName
from copilot.engine.mcp_server.tools import MAX_CHARS, register_tools
from copilot.engine.telemetry import TelemetryProvider
from tests.unit.engine.mcp_server.tools.calling import CALLS, ask
from tests.unit.engine.mcp_server.tools.stub_provider import SERVICES, StubProvider, examples
from tests.unit.engine.telemetry.analysis.builders import record


@dataclass
class _Report:
    unavailable: bool = False
    truncated: bool = False


@dataclass(frozen=True)
class _Call:
    tool: ToolName
    arguments: ToolArguments
    services: frozenset[str] = SERVICES
    caller: Caller = field(
        default_factory=lambda: Caller(subject="test", role=Role.AGENT, scope="live", jti="1")
    )
    report: _Report = field(default_factory=_Report)


@dataclass
class _Resolver:
    provider: TelemetryProvider

    async def resolve(self, caller: Caller) -> TelemetryProvider:
        return self.provider


def allowed(tool: ToolName, **arguments: Any) -> _Call:
    return _Call(tool, CATALOGUE[tool].model_validate({**CALLS[tool], **arguments}))


def server_for(call: _Call | None, provider: TelemetryProvider, timeout_s: float = 20) -> MCPServer[Any]:
    def call_of(_ctx: object) -> _Call:
        if call is None:
            raise RuntimeError("the request did not pass the access checks")
        return call

    server = MCPServer("test", log_level=None)
    register_tools(server, call_of, _Resolver(provider), timeout_s)
    return server


def comparable(schema: dict[str, Any]) -> dict[str, Any]:
    """The part of a schema that decides which arguments are valid."""
    properties = {
        name: {key: value for key, value in entry.items() if key not in {"title", "description"}}
        for name, entry in schema["properties"].items()
    }
    return {"properties": properties, "required": sorted(schema["required"])}


async def test_every_schema_is_flat_and_matches_the_catalogue() -> None:
    async with Client(server_for(None, StubProvider())) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {name.value for name in ToolName}
    for name, model in CATALOGUE.items():
        published = tools[name.value].input_schema
        assert comparable(published) == comparable(model.model_json_schema()), name
        assert "$defs" not in published
        assert all(entry["description"] for entry in published["properties"].values())
        assert tools[name.value].description
        assert tools[name.value].output_schema is None


async def test_a_tool_runs_on_the_checked_arguments_not_on_the_sent_ones(
    provider: TelemetryProvider,
) -> None:
    call = allowed(ToolName.ERROR_SIGNATURES, service="payments")
    async with Client(server_for(call, provider)) as client:
        sent = {**CALLS[ToolName.ERROR_SIGNATURES], "service": "gateway"}
        result = await client.call_tool("error_signatures", sent)
    (block,) = result.content
    assert block.type == "text"
    assert json.loads(block.text) == await ask(provider, ToolName.ERROR_SIGNATURES, SERVICES)
    assert result.structured_content is None


@pytest.mark.parametrize("call", [None, allowed(ToolName.SERVICE_GRAPH)])
async def test_a_request_without_its_own_checked_call_never_reaches_the_data(call: _Call | None) -> None:
    provider = StubProvider()
    async with Client(server_for(call, provider)) as client:
        result = await client.call_tool("error_signatures", CALLS[ToolName.ERROR_SIGNATURES])
    assert result.is_error
    assert provider.asked == {}


async def test_the_audit_log_learns_how_the_answer_ended() -> None:
    call = allowed(ToolName.ERROR_RATE)
    async with Client(server_for(call, StubProvider())) as client:
        await client.call_tool("error_rate", CALLS[ToolName.ERROR_RATE])
    assert call.report == _Report(unavailable=True)
    cut = StubProvider(log_examples=examples([record("x")], truncated=True))
    partial = allowed(ToolName.LOG_ERRORS)
    async with Client(server_for(partial, cut)) as client:
        await client.call_tool("log_errors", CALLS[ToolName.LOG_ERRORS])
    assert partial.report == _Report(truncated=True)


class _Hanging(StubProvider):
    async def trace(self, trace_id: str) -> Any:
        await asyncio.Event().wait()


async def test_a_hanging_source_is_given_up() -> None:
    call = allowed(ToolName.GET_TRACE)
    async with Client(server_for(call, _Hanging(), timeout_s=0.05)) as client:
        result = await client.call_tool("get_trace", CALLS[ToolName.GET_TRACE])
    (block,) = result.content
    assert block.type == "text"
    assert json.loads(block.text)["reason"] == "source_unavailable"
    assert call.report.unavailable


def test_the_evidence_line_still_fits_into_the_limit() -> None:
    assert MAX_CHARS + len("\nevidence_id: ev_" + "0" * 16) <= 6000
