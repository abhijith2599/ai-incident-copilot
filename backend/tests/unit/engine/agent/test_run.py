"""The graph from the alert of the committed recording to a report, with a scripted model."""

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.agent.contracts import RunReport, RunStatus, RunStop
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore, StoredRun
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.recorder.errors import StaleRecordingError
from tests.unit.engine.agent.parts import (
    NoTools,
    Script,
    ScriptedChat,
    deps,
    diagnosis,
    hypothesis,
    recorded_run,
    run_request,
    tools_for,
    wanted,
)

LATER = datetime(2026, 12, 2, 8, tzinfo=UTC)


def evidence_id(request: ChatRequest, tool: str, service: str) -> str:
    """The id of an answer, read from the prompt as a model would."""
    match = re.search(rf"^(ev_\w+) {tool} (?:.* )?{service} ", request.messages[1].content, re.MULTILINE)
    assert match, f"{tool} of {service} is not in the prompt"
    return match[1]


def asks_for_more(request: ChatRequest) -> dict[str, Any]:
    checks = [wanted("run_shell", service="payments"), wanted("cpu_cores", service="payments")]
    return blames_payments(request) | {"wanted_checks": checks}


def blames_payments(request: ChatRequest) -> dict[str, Any]:
    cited = evidence_id(request, "container_restarts", "payments")
    return diagnosis(hypotheses=[hypothesis("payments", cited)], not_enough_evidence=None)


def only_run(store: InMemoryRunStore) -> StoredRun:
    [stored] = store.entries()
    return stored


async def finished_run(directory: Path) -> tuple[RunReport, ScriptedChat, InMemoryRunStore]:
    run, chat, store = await recorded_run(), ScriptedChat(asks_for_more, blames_payments), InMemoryRunStore()
    async with tools_for(run, directory) as (tools, served):
        report = await run_agent(run, deps(chat, tools, store, max_evidence_chars=40_000))
        assert len(served.store.log.entries()) == len(only_run(store).evidence)
    return report, chat, store


async def test_a_recorded_incident_runs_from_alert_to_report(tmp_path: Path) -> None:
    report, chat, store = await finished_run(tmp_path)

    assert report.status is RunStatus.DIAGNOSED
    assert report.hypotheses[0].component == "payments"
    assert [line.evidence_id for line in report.evidence] == list(report.hypotheses[0].evidence_ids)
    assert [item.check.tool for item in report.rejected_checks] == ["run_shell"]
    assert [key.seq for key, _ in chat.asked] == [1, 3]
    assert "cpu_cores" in chat.asked[1][1].messages[-1].content
    assert (only_run(store).status, only_run(store).report) == (RunStatus.DIAGNOSED, report)


async def test_two_runs_ask_and_report_exactly_the_same(tmp_path: Path) -> None:
    first, first_chat, _ = await finished_run(tmp_path)
    second, second_chat, _ = await finished_run(tmp_path)

    assert first == second
    hashes = [[request.sha256() for _, request in chat.asked] for chat in (first_chat, second_chat)]
    assert hashes[0] == hashes[1]


async def test_a_second_round_is_the_last() -> None:
    # A different check each time, or the refusal of repeats would end the run instead of the limit.
    def more(service: str) -> Script:
        return lambda _: diagnosis(wanted_checks=[wanted("cpu_cores", service=service)])

    chat = ScriptedChat(more("web"), more("orders"), more("payments"))
    report = await run_agent(run_request(), deps(chat, NoTools(), InMemoryRunStore()))

    assert len(chat.asked) == 2
    assert report.status is RunStatus.NOT_ENOUGH_EVIDENCE
    assert report.unavailable


@pytest.mark.parametrize("answer", ["", "sorry", "{}"])
async def test_an_unusable_answer_ends_as_not_diagnosed(answer: str) -> None:
    store = InMemoryRunStore()
    report = await run_agent(run_request(), deps(ScriptedChat(*[lambda _: answer] * 2), NoTools(), store))

    assert report.status is only_run(store).status is RunStatus.NOT_DIAGNOSED
    assert report.hypotheses == ()


async def test_a_citation_of_something_never_shown_ends_as_not_diagnosed(tmp_path: Path) -> None:
    def forges(request: ChatRequest) -> dict[str, Any]:
        answer = blames_payments(request)
        answer["hypotheses"][0]["evidence_ids"].append("ev_ffffffffffffffff")
        return answer

    run, store = await recorded_run(), InMemoryRunStore()
    async with tools_for(run, tmp_path) as (tools, _):
        report = await run_agent(
            run, deps(ScriptedChat(forges, forges), tools, store, max_evidence_chars=40_000)
        )

    assert report.status is only_run(store).status is RunStatus.NOT_DIAGNOSED
    assert report.hypotheses == ()


@pytest.mark.parametrize(
    ("error", "status", "stop"),
    [
        (
            LlmDeferredError(DeferReason.DAY_LIMIT, retry_at=LATER),
            RunStatus.DEFERRED,
            RunStop(code="day_limit", retry_at=LATER),
        ),
        (StaleRecordingError(), RunStatus.FAILED, RunStop(code="recorder.stale")),
        (ToolAccessError(), RunStatus.FAILED, RunStop(code="agent.tools_unreachable")),
        (RuntimeError("broken"), RunStatus.FAILED, RunStop(code="internal_error")),
    ],
)
async def test_a_run_that_stops_is_stored_and_raises(
    error: Exception, status: RunStatus, stop: RunStop
) -> None:
    def fail(_: ChatRequest) -> str:
        raise error

    store = InMemoryRunStore()
    with pytest.raises(type(error)):
        await run_agent(run_request(), deps(ScriptedChat(fail), NoTools(), store))

    stored = only_run(store)
    assert (stored.status, stored.report, stored.stop) == (status, None, stop)


async def test_an_interrupted_run_is_stored_as_deferred() -> None:
    asked = asyncio.Event()

    class NeverAnswers(ScriptedChat):
        async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
            asked.set()
            await asyncio.Event().wait()
            raise AssertionError

    store = InMemoryRunStore()
    run = asyncio.create_task(run_agent(run_request(), deps(NeverAnswers(), NoTools(), store)))
    await asked.wait()
    run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await run
    stored = only_run(store)
    assert (stored.status, stored.stop) == (RunStatus.DEFERRED, RunStop(code="interrupted"))


async def test_request_and_route_must_agree_on_a_pinned_model() -> None:
    parts = deps(
        ScriptedChat(), NoTools(), InMemoryRunStore(), route=Route(tier="strong", models=("model-a",))
    )

    with pytest.raises(ValueError, match="pinned"):
        await run_agent(run_request(), parts)
