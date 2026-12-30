"""What becomes of the first diagnosis when the second round goes wrong."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from copilot.core.errors import AppError
from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import (
    AlertFacts,
    Compressed,
    Evidence,
    EvidenceTools,
    RunRequest,
    RunStatus,
    ToolFailure,
    ToolRequest,
)
from copilot.engine.agent.errors import RunTimeoutError, ToolAccessError
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from tests.unit.engine.agent.parts import (
    QuietTools,
    ScriptedChat,
    deps,
    diagnosis,
    hypothesis,
    recorded_run,
    run_request,
    tools_for,
    wanted,
)
from tests.unit.engine.agent.test_run import evidence_id

FAILOVER = Route(tier="strong", models=("model-a", "model-b"))
LATER = datetime(2026, 12, 2, 8, tzinfo=UTC)


def blames_web(request: ChatRequest) -> dict[str, Any]:
    cited = evidence_id(request, "error_rate", "web")
    more = [wanted("cpu_cores", service="payments", start="2026-12-01T09:50:00Z")]
    return diagnosis(hypotheses=[hypothesis("web", cited)], wanted_checks=more, not_enough_evidence=None)


class LeavesInRoundTwo(QuietTools):
    async def call_many(self, requests: Sequence[ToolRequest]) -> list[Evidence | ToolFailure]:
        if any(request.asked_by_model for request in requests):
            raise ToolAccessError
        return await super().call_many(requests)


class LimitedInRoundTwo(ScriptedChat):
    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        if key.seq > 1:
            raise LlmDeferredError(DeferReason.DAY_LIMIT, retry_at=LATER)
        return await super().complete(key, request)


class SilentInRoundTwo(ScriptedChat):
    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        if key.seq > 1:
            await anyio.sleep_forever()
        return await super().complete(key, request)


ENDS = pytest.mark.parametrize(
    ("chat", "tools", "problem", "error", "status"),
    [
        (LimitedInRoundTwo, QuietTools, "day_limit", LlmDeferredError, RunStatus.DEFERRED),
        (SilentInRoundTwo, QuietTools, "agent.time_used_up", RunTimeoutError, RunStatus.DEFERRED),
        (ScriptedChat, LeavesInRoundTwo, "agent.tools_unreachable", ToolAccessError, RunStatus.FAILED),
    ],
    ids=["limit", "time cap", "tool server"],
)


@ENDS
async def test_a_run_with_failover_keeps_its_first_diagnosis(
    chat: type[ScriptedChat],
    tools: type[EvidenceTools],
    problem: str,
    error: type[AppError],
    status: RunStatus,
) -> None:
    store, run = InMemoryRunStore(), run_request(pinned=False)
    parts = deps(chat(blames_web), tools(), store, route=FAILOVER, max_seconds=0.5)

    report = await run_agent(run, parts)

    assert report.status is store.get(run.run_id).status is RunStatus.DIAGNOSED
    assert report.second_round_problem == problem
    assert report.hypotheses[0].component == "web"
    never_asked = [text for text in report.unavailable if text.endswith("(round not finished)")]
    assert bool(never_asked) is (error is ToolAccessError)


@ENDS
async def test_a_pinned_run_is_a_measurement_and_ends_with_the_error(
    chat: type[ScriptedChat],
    tools: type[EvidenceTools],
    problem: str,
    error: type[AppError],
    status: RunStatus,
) -> None:
    store, run = InMemoryRunStore(), run_request()

    with pytest.raises(error):
        await run_agent(run, deps(chat(blames_web), tools(), store, max_seconds=0.5))

    stored = store.get(run.run_id)
    assert stored.status is status
    assert stored.stop is not None
    assert stored.stop.code == problem


async def test_without_a_first_diagnosis_there_is_nothing_to_keep() -> None:
    def fail(_: ChatRequest) -> str:
        raise LlmDeferredError(DeferReason.DAY_LIMIT)

    store, run = InMemoryRunStore(), run_request(pinned=False)
    with pytest.raises(LlmDeferredError):
        await run_agent(run, deps(ScriptedChat(fail), QuietTools(), store, route=FAILOVER))

    assert store.get(run.run_id).status is RunStatus.DEFERRED


async def test_evidence_that_the_second_round_pushes_out_stays_in_the_report(tmp_path: Path) -> None:
    """The report shows what the kept diagnosis was based on, not what the model saw last."""
    seen: list[Compressed] = []

    def less_room_later(
        items: Sequence[Evidence | ToolFailure], alert: AlertFacts, max_chars: int
    ) -> Compressed:
        seen.append(compress(items, alert, 2_500 if seen else max_chars))
        return seen[-1]

    def blames_redis(request: ChatRequest) -> dict[str, Any]:
        cited = evidence_id(request, "container_restarts", "shoplite-redis")
        more = [wanted("log_errors", service="payments")]
        blamed = hypothesis("shoplite-redis", cited)
        return diagnosis(hypotheses=[blamed], wanted_checks=more, not_enough_evidence=None)

    run: RunRequest = await recorded_run()
    async with tools_for(run, tmp_path) as (tools, _):
        chat = ScriptedChat(blames_redis, lambda _: "")
        report = await run_agent(run, deps(chat, tools, InMemoryRunStore(), compress=less_room_later))

    [cited] = report.hypotheses[0].evidence_ids
    assert cited in seen[0].shown_ids
    assert cited not in seen[1].shown_ids
    assert [line.evidence_id for line in report.evidence] == [cited]
    assert report.dropped == seen[0].dropped
