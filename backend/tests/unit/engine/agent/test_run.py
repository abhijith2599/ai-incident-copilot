"""The graph from the alert of the committed recording to a report, with a scripted model."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.agent.contracts import Evidence, RunReport, RunStatus, RunStop, ToolFailure, ToolRequest
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore, StoredRun
from copilot.engine.llm_gateway.contracts import ChatRequest, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.recorder.errors import StaleRecordingError
from tests.unit.engine.agent.parts import (
    QuietTools,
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
    checks = [wanted("run_shell", service="payments"), wanted("log_errors", service="payments")]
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
    assert "log_errors payments" in chat.asked[1][1].messages[-1].content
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
    report = await run_agent(run_request(), deps(chat, QuietTools(), InMemoryRunStore()))

    assert len(chat.asked) == 2
    assert report.status is RunStatus.NOT_ENOUGH_EVIDENCE
    assert report.unavailable
    assert [item.reason for item in report.rejected_checks] == ["no round left"]
    assert report.second_round_problem is None


@pytest.mark.parametrize(
    ("answers", "problem"),
    [(("",), "llm.cut_off"), (("sorry", "sorry"), "llm.invalid_answer")],
    ids=["cut off", "invalid twice"],
)
async def test_an_unusable_second_answer_keeps_the_first_diagnosis(
    tmp_path: Path, answers: tuple[str, ...], problem: str
) -> None:
    run, store = await recorded_run(), InMemoryRunStore()
    chat = ScriptedChat(asks_for_more, *[lambda _, text=text: text for text in answers])
    async with tools_for(run, tmp_path) as (tools, _):
        report = await run_agent(run, deps(chat, tools, store))

    assert report.status is only_run(store).status is RunStatus.DIAGNOSED
    assert report.second_round_problem == problem
    assert report.hypotheses[0].component == "payments"
    assert report.evidence[0].text.startswith("container_restarts payments")
    assert [item.check.tool for item in report.rejected_checks] == ["run_shell"]


async def test_a_careless_citation_is_left_out_of_the_report_and_counted(tmp_path: Path) -> None:
    def careless(request: ChatRequest) -> dict[str, Any]:
        fitting = evidence_id(request, "container_restarts", "payments")
        other = evidence_id(request, "container_restarts", "inventory")
        blamed = hypothesis("payments", other, fitting)
        return diagnosis(hypotheses=[blamed], not_enough_evidence="Not needed.")

    run, chat = await recorded_run(), ScriptedChat(careless)
    async with tools_for(run, tmp_path) as (tools, _):
        report = await run_agent(run, deps(chat, tools, InMemoryRunStore()))

    assert len(chat.asked) == 1  # no repair
    assert report.citations_dropped == 1
    assert report.not_enough_evidence is None
    assert [line.evidence_id for line in report.evidence] == list(report.hypotheses[0].evidence_ids)
    assert len(report.evidence) == 1


async def test_without_a_model_in_round_two_the_run_is_deferred(tmp_path: Path) -> None:
    def fail(_: ChatRequest) -> str:
        raise LlmDeferredError(DeferReason.DAY_LIMIT, retry_at=LATER)

    run, store = await recorded_run(), InMemoryRunStore()
    async with tools_for(run, tmp_path) as (tools, _):
        with pytest.raises(LlmDeferredError):
            await run_agent(run, deps(ScriptedChat(asks_for_more, fail), tools, store))

    assert only_run(store).status is RunStatus.DEFERRED
    assert only_run(store).report is None


async def test_a_tool_server_that_goes_away_ends_the_run() -> None:
    class Leaving(QuietTools):
        calls = 0

        async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
            self.calls += 1
            if self.calls > 1:
                raise ToolAccessError
            return await super().call_many(requests)

    store, chat = InMemoryRunStore(), ScriptedChat()
    with pytest.raises(ToolAccessError):
        await run_agent(run_request(), deps(chat, Leaving(), store))

    assert only_run(store).stop == RunStop(code="agent.tools_unreachable")
    assert chat.asked == []


@pytest.mark.parametrize("answer", ["", "sorry", "{}"])
async def test_an_unusable_answer_ends_as_not_diagnosed(answer: str) -> None:
    store = InMemoryRunStore()
    report = await run_agent(run_request(), deps(ScriptedChat(*[lambda _: answer] * 2), QuietTools(), store))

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
        await run_agent(run_request(), deps(ScriptedChat(fail), QuietTools(), store))

    stored = only_run(store)
    assert (stored.status, stored.report, stored.stop) == (status, None, stop)


async def test_request_and_route_must_agree_on_a_pinned_model() -> None:
    parts = deps(
        ScriptedChat(), QuietTools(), InMemoryRunStore(), route=Route(tier="strong", models=("model-a",))
    )

    with pytest.raises(ValueError, match="pinned"):
        await run_agent(run_request(), parts)
