"""Simple parts for the graph: a scripted model, runs in memory and the tool server in this process."""

import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2

from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import (
    AgentDeps,
    AlertFacts,
    Evidence,
    EvidenceTools,
    RunReport,
    RunRequest,
    RunStatus,
    RunStop,
    ToolFailure,
    ToolFailureCode,
    ToolRequest,
)
from copilot.engine.agent.tool_client import McpEvidenceTools, open_tools
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from copilot.engine.llm_gateway.structured import StructuredChat
from copilot.engine.telemetry.models import TimeWindow
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from copilot.run_token import RunTokenSource
from tests.unit.engine.llm_gateway.requests import chat_response
from tests.unit.mcp_app.harness import SNAPSHOTS, URL, Served, serve

RECORDED = SNAPSHOTS / "recorded"
INCIDENT = "inc-20261227T010000Z-4e1894"
ROUTE = Route(tier="strong", models=("model-a",), pinned=True)
Script = Callable[[ChatRequest], dict[str, Any] | str]


class ScriptedChat:
    """A `ChatClient` that answers with one script after the other."""

    def __init__(self, *scripts: Script) -> None:
        self._scripts = list(scripts)
        self.asked: list[tuple[CallKey, ChatRequest]] = []

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        self.asked.append((key, request))
        answer = self._scripts.pop(0)(request)
        return chat_response(text=answer if isinstance(answer, str) else json.dumps(answer))


class MemoryRuns:
    """A `RunStore` for one run."""

    def __init__(self) -> None:
        self.status: RunStatus | None = None
        self.report: RunReport | None = None
        self.stop: RunStop | None = None
        self.evidence: list[Evidence] = []

    async def start(self, request: RunRequest, route: Route) -> None:
        self.status = RunStatus.RUNNING

    async def add_evidence(self, run_id: UUID, items: Sequence[Evidence]) -> None:
        self.evidence += items

    async def finish(
        self, run_id: UUID, status: RunStatus, *, report: RunReport | None = None, stop: RunStop | None = None
    ) -> None:
        self.status, self.report, self.stop = status, report, stop


class NoTools:
    """`EvidenceTools` where every call fails."""

    async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
        return [ToolFailure(request=request, code=ToolFailureCode.FAILED) for request in requests]


async def recorded_run() -> RunRequest:
    """A run for the committed recording, prepared the way the command line will do it."""
    provider = SnapshotProvider.open(RECORDED / INCIDENT)
    alerts = await provider.alerts(TimeWindow.around(provider.manifest.started_at, minutes=1))
    return RunRequest(
        run_id=uuid4(),
        alert=AlertFacts.of(alerts.items[0]),
        scope=f"snapshot:{INCIDENT}",
        as_of=provider.manifest.window.end,
        pinned=True,
    )


def tokens_for(run: RunRequest, served: Served) -> RunTokenSource:
    """Tokens as the command line will mint them, signed with the key the served app trusts."""
    return RunTokenSource(served.signer, run.run_id, run.scope)


@asynccontextmanager
async def tools_on(served: Served, run: RunRequest, **options: Any) -> AsyncIterator[McpEvidenceTools]:
    """The real tool client of one run on the served app."""
    transport = httpx2.ASGITransport(app=served.app)
    async with open_tools(URL, tokens_for(run, served), transport=transport, **options) as tools:
        yield tools


@asynccontextmanager
async def tools_for(run: RunRequest, directory: Path) -> AsyncIterator[tuple[McpEvidenceTools, Served]]:
    """The tools of one run on a server of its own."""
    async with serve(directory, snapshot_dir=RECORDED) as served, tools_on(served, run) as tools:
        yield tools, served


def deps(chat: ScriptedChat, tools: EvidenceTools, store: MemoryRuns, **changes: Any) -> AgentDeps:
    values: dict[str, Any] = {
        "llm": StructuredChat(chat),
        "tools": tools,
        "compress": compress,
        "store": store,
        "route": ROUTE,
    }
    return AgentDeps(**(values | changes))


def tool_request(tool: str = "error_rate", **arguments: Any) -> ToolRequest:
    return ToolRequest.model_validate({"tool": tool, "arguments": arguments})


def run_request(**changes: Any) -> RunRequest:
    """A run about a made-up shop, without any data behind it."""
    alert = AlertFacts.model_validate(
        {
            "name": "HighErrorRate",
            "service": "web",
            "symptom": "error_rate",
            "severity": "page",
            "starts_at": "2026-12-01T10:00:00Z",
        }
    )
    values: dict[str, Any] = {
        "run_id": uuid4(),
        "alert": alert,
        "scope": "live",
        "as_of": alert.starts_at + timedelta(minutes=2),
        "pinned": True,
    }
    return RunRequest(**(values | changes))


def wanted(tool: str, **changes: Any) -> dict[str, Any]:
    names = ("service", "start", "end", "trace_id", "commit", "contains", "errors_only")
    return {"tool": tool, **dict.fromkeys(names), "reason": "It would decide.", **changes}


def diagnosis(**changes: Any) -> dict[str, Any]:
    empty: dict[str, Any] = {"hypotheses": [], "ruled_out": [], "wanted_checks": []}
    return empty | {"not_enough_evidence": "No errors are visible."} | changes


def hypothesis(component: str, *evidence_ids: str, **changes: Any) -> dict[str, Any]:
    values = {"target": None, "category": "code_change", "claim": "A change broke it."}
    return {
        "component": component,
        **values,
        "evidence_ids": list(evidence_ids),
        "independent_of_first": False,
        **changes,
    }
