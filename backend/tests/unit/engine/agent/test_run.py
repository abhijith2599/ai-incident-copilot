"""The graph from the alert of the committed recording to a report, with a scripted model."""

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.agent.contracts import RunReport, RunStatus
from copilot.engine.agent.run import run_agent
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from tests.unit.engine.agent.parts import (
    MemoryRuns,
    NoTools,
    ScriptedChat,
    deps,
    diagnosis,
    hypothesis,
    recorded_run,
    run_request,
    tools_for,
    wanted,
)


def evidence_id(request: ChatRequest, tool: str, service: str) -> str:
    """The id of an answer, read from the prompt as a model would."""
    match = re.search(rf"^(ev_\w+) {tool} .*\"{service}\"", request.messages[-1].content, re.MULTILINE)
    assert match, f"{tool} of {service} is not in the prompt"
    return match[1]


def asks_for_more(request: ChatRequest) -> dict[str, Any]:
    checks = [wanted("run_shell", service="payments"), wanted("cpu_cores", service="payments")]
    return blames_payments(request) | {"wanted_checks": checks}


def blames_payments(request: ChatRequest) -> dict[str, Any]:
    cited = evidence_id(request, "container_restarts", "payments")
    return diagnosis(hypotheses=[hypothesis("payments", cited)], not_enough_evidence=None)


async def finished_run(directory: Path) -> tuple[RunReport, ScriptedChat, MemoryRuns]:
    run, chat, store = await recorded_run(), ScriptedChat(asks_for_more, blames_payments), MemoryRuns()
    async with tools_for(run, directory) as (tools, served):
        report = await run_agent(run, deps(chat, tools, store, max_evidence_chars=40_000))
        assert len(served.store.log.entries()) == len(store.evidence)
    return report, chat, store


async def test_a_recorded_incident_runs_from_alert_to_report(tmp_path: Path) -> None:
    report, chat, store = await finished_run(tmp_path)

    assert report.status is RunStatus.DIAGNOSED
    assert report.hypotheses[0].component == "payments"
    assert [line.evidence_id for line in report.evidence] == list(report.hypotheses[0].evidence_ids)
    assert [item.check.tool for item in report.rejected_checks] == ["run_shell"]
    assert [key.seq for key, _ in chat.asked] == [1, 3]
    assert "cpu_cores" in chat.asked[1][1].messages[-1].content
    assert (store.status, store.report) == (RunStatus.DIAGNOSED, report)


async def test_two_runs_ask_and_report_exactly_the_same(tmp_path: Path) -> None:
    first, first_chat, _ = await finished_run(tmp_path)
    second, second_chat, _ = await finished_run(tmp_path)

    assert first == second
    hashes = [[request.sha256() for _, request in chat.asked] for chat in (first_chat, second_chat)]
    assert hashes[0] == hashes[1]


async def test_a_second_round_is_the_last() -> None:
    def always_more(_: ChatRequest) -> dict[str, Any]:
        return diagnosis(wanted_checks=[wanted("cpu_cores", service="web")])

    chat = ScriptedChat(always_more, always_more, always_more)
    report = await run_agent(run_request(), deps(chat, NoTools(), MemoryRuns()))

    assert len(chat.asked) == 2
    assert report.status is RunStatus.NOT_ENOUGH_EVIDENCE
    assert report.unavailable


@pytest.mark.parametrize("answer", ["", "sorry", "{}"])
async def test_an_unusable_answer_ends_as_not_diagnosed(answer: str) -> None:
    store = MemoryRuns()
    report = await run_agent(run_request(), deps(ScriptedChat(lambda _: answer), NoTools(), store))

    assert report.status is store.status is RunStatus.NOT_DIAGNOSED
    assert report.hypotheses == ()


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (LlmDeferredError(DeferReason.DAY_LIMIT), RunStatus.DEFERRED),
        (RuntimeError("broken"), RunStatus.FAILED),
    ],
)
async def test_a_run_that_stops_is_stored_and_raises(error: Exception, status: RunStatus) -> None:
    def fail(_: ChatRequest) -> str:
        raise error

    store = MemoryRuns()
    with pytest.raises(type(error)):
        await run_agent(run_request(), deps(ScriptedChat(fail), NoTools(), store))

    assert (store.status, store.report) == (status, None)


async def test_an_interrupted_run_is_stored_as_deferred() -> None:
    asked = asyncio.Event()

    class NeverAnswers(ScriptedChat):
        async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
            asked.set()
            await asyncio.Event().wait()
            raise AssertionError

    store = MemoryRuns()
    run = asyncio.create_task(run_agent(run_request(), deps(NeverAnswers(), NoTools(), store)))
    await asked.wait()
    run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await run
    assert store.status is RunStatus.DEFERRED


async def test_request_and_route_must_agree_on_a_pinned_model() -> None:
    parts = deps(ScriptedChat(), NoTools(), MemoryRuns(), route=Route(tier="strong", models=("model-a",)))

    with pytest.raises(ValueError, match="pinned"):
        await run_agent(run_request(), parts)
