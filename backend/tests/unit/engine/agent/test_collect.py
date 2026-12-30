"""The whole call plan on the committed recording."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from copilot.engine.agent.contracts import Evidence, RunStatus, ToolFailure, ToolRequest
from copilot.engine.agent.errors import NoOverviewError
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from tests.unit.engine.agent.compression.samples import DAY, NOW, Json, evidence
from tests.unit.engine.agent.parts import (
    SERVICES,
    NoTools,
    QuietTools,
    ScriptedChat,
    deps,
    diagnosis,
    recorded_run,
    run_request,
    tools_for,
    wanted,
)


async def test_every_call_of_the_plan_is_made_once_and_answered(tmp_path: Path) -> None:
    run, store = await recorded_run(), InMemoryRunStore()
    chat = ScriptedChat(lambda _: diagnosis())
    async with tools_for(run, tmp_path) as (tools, _):
        report = await run_agent(run, deps(chat, tools, store))

    asked = [item.request for item in store.get(run.run_id).evidence]
    names = [request.tool.value for request in asked]
    assert names[:5] == ["error_rate", "latency_p95", "service_graph", "service_graph", "recent_deploys"]
    for service in SERVICES:
        own = [r.tool.value for r in asked if r.arguments.get("service") == service]
        assert own.count("error_signatures") == 2
        assert own.count("container_restarts") == 1
    assert names.count("cpu_cores") <= 2
    assert "db_connections" in names
    assert names.count("slow_traces") == names.count("get_trace") == 1
    # Twelve characters, as in the list of deploys: only that form can be cited.
    assert [r.arguments["commit"] for r in asked if r.tool == "diff"] == ["6a60ab9e3ee2", "87e6e4ecdde4"]
    assert len({request.fingerprint for request in asked}) == len(asked)
    assert report.dropped == ()
    evidence_text = chat.asked[0][1].messages[1].content
    assert "before = 01:21:50-01:31:50" in evidence_text


async def test_without_any_answer_no_model_is_asked() -> None:
    run, store, chat = run_request(), InMemoryRunStore(), ScriptedChat()

    with pytest.raises(NoOverviewError):
        await run_agent(run, deps(chat, NoTools(), store))

    assert chat.asked == []
    stored = store.get(run.run_id)
    assert stored.status is RunStatus.FAILED
    assert stored.stop and stored.stop.code == "agent.no_overview"


class OddTools(QuietTools):
    """Answers with values that no tool should send."""

    def __init__(self) -> None:
        self.asked: list[ToolRequest] = []

    async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
        self.asked += requests
        return await super().call_many(requests)

    def _answer(self, request: ToolRequest) -> Evidence | ToolFailure:
        trace = {
            "trace_id": "../x",
            "root": "r",
            "start": f"{DAY}T10:00:00Z",
            "duration_ms": 1,
            "error": True,
        }
        deploy = {"service": "web", "deployed_at": f"{DAY}T09:58:00Z", "commit": "HEAD;", "message": "m"}
        answers: dict[str, Json] = {
            "service_graph": {"window": NOW, "edges": [{"callee": "db"}]},
            "slow_traces": {"window": NOW, "matched": 1, "traces": [trace]},
            "recent_deploys": {"window": NOW, "deploys": [deploy]},
        }
        if request.tool.value not in answers:
            return super()._answer(request)
        return evidence(request.tool.value, answers[request.tool.value], **request.arguments)


async def test_odd_answers_do_not_end_a_run() -> None:
    run, tools = run_request(), OddTools()

    report = await run_agent(run, deps(ScriptedChat(lambda _: diagnosis()), tools, InMemoryRunStore()))

    assert report.status is RunStatus.NOT_ENOUGH_EVIDENCE
    assert not {"diff", "get_trace"} & {request.tool.value for request in tools.asked}


async def test_a_list_that_the_model_asked_for_brings_no_trace(tmp_path: Path) -> None:
    run, store = await recorded_run(), InMemoryRunStore()
    more = diagnosis(wanted_checks=[wanted("slow_traces", service="payments")])
    chat = ScriptedChat(lambda _: more, lambda _: diagnosis())
    async with tools_for(run, tmp_path) as (tools, _):
        await run_agent(run, deps(chat, tools, store))

    names = [item.request.tool.value for item in store.get(run.run_id).evidence]
    assert (names.count("slow_traces"), names.count("get_trace")) == (2, 1)
