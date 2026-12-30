"""The client against the served app: parallel runs, expiry, refusals and what the audit log keeps."""

import asyncio
import logging
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from mcp.shared.exceptions import MCPError

from copilot.engine.agent.citations import citation_problems
from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import (
    Diagnosis,
    Evidence,
    RunRequest,
    ToolFailure,
    ToolFailureCode,
    ToolRequest,
)
from copilot.engine.agent.errors import ToolAccessError
from copilot.engine.agent.tool_client import McpEvidenceTools, open_tools
from copilot.engine.mcp_server.audit import InMemoryAuditLog
from copilot.engine.mcp_server.contracts import DecisionCode, ToolCallRecord
from copilot.run_token import RunTokenSource
from tests.unit.engine.agent.parts import (
    RECORDED,
    diagnosis,
    hypothesis,
    recorded_run,
    tool_request,
    tools_on,
)
from tests.unit.mcp_app.harness import URL, Served, Store, serve

WINDOW = {"start": "2026-12-27T01:00:00Z", "end": "2026-12-27T01:05:00Z"}


class SlowLog(InMemoryAuditLog):
    """Holds every call at the server for a moment, so that calls sent together are there together."""

    async def record(self, call: ToolCallRecord) -> None:
        await asyncio.sleep(0.05)
        await super().record(call)


def slow_store() -> Store:
    store = Store()
    store.log = SlowLog()
    return store


def questions(tool: str, *services: str) -> list[ToolRequest]:
    return [tool_request(tool, service=service, **WINDOW) for service in services]


SERVICES = ("gateway", "orders", "payments")


async def ask_all(served: Served, runs: list[RunRequest], **options: Any) -> list[list[Any]]:
    async def ask(run: RunRequest, tool: str) -> list[Any]:
        async with tools_on(served, run, **options) as tools:
            return await tools.call_many(questions(tool, *SERVICES))

    tools = ("error_signatures", "container_restarts", "error_rate", "latency_p95")
    return await asyncio.gather(*(ask(run, tool) for run, tool in zip(runs, tools, strict=False)))


async def test_two_runs_at_once_lose_and_mix_nothing(tmp_path: Path) -> None:
    runs = [await recorded_run(), await recorded_run()]
    async with serve(tmp_path, slow_store(), snapshot_dir=RECORDED) as served:
        answered = await ask_all(served, runs, pauses_s=())
        entries = served.store.log.entries()

    for results, tool, run in zip(answered, ("error_signatures", "container_restarts"), runs, strict=True):
        assert [item.request for item in results] == questions(tool, *SERVICES)
        assert all(isinstance(item, Evidence) for item in results)
        recorded = [(call, done) for call, done in entries if call.caller.run_id == run.run_id]
        assert {done.evidence_id for _, done in recorded if done} == {item.evidence_id for item in results}
        assert {call.tool for call, _ in recorded} == {tool}
        assert {call.caller.subject for call, _ in recorded} == {f"agent:{run.run_id}"}
    assert len(entries) == 6


async def test_two_runs_that_share_a_subject_get_in_each_others_way(tmp_path: Path) -> None:
    run = await recorded_run()  # the same run id twice, so the same subject
    async with serve(tmp_path, slow_store(), snapshot_dir=RECORDED) as served:
        answered = await ask_all(served, [run, run], pauses_s=())

    failed = [item.code for results in answered for item in results if isinstance(item, ToolFailure)]
    assert failed == [ToolFailureCode.RATE_LIMITED] * 3


async def test_four_runs_share_ten_places_and_all_get_their_answers(tmp_path: Path) -> None:
    runs = [await recorded_run() for _ in range(4)]
    async with serve(tmp_path, slow_store(), snapshot_dir=RECORDED) as served:
        at_once = await ask_all(served, runs, pauses_s=())
        again = await ask_all(served, runs, pauses_s=(0.2, 0.4, 0.8, 1.6))

    refused = [item for results in at_once for item in results if isinstance(item, ToolFailure)]
    assert [item.code for item in refused] == [ToolFailureCode.RATE_LIMITED] * 2  # 12 calls, 10 places
    assert all(isinstance(item, Evidence) for results in again for item in results)


async def test_a_token_that_ends_during_a_run_is_minted_again_and_never_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    run, sent = await recorded_run(), []

    class Seen(httpx2.ASGITransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            sent.append(request.headers["authorization"].removeprefix("Bearer "))
            return await super().handle_async_request(request)

    async with serve(tmp_path, snapshot_dir=RECORDED) as served:
        lifetime = timedelta(seconds=3)
        tokens = RunTokenSource(served.signer, run.run_id, run.scope, lifetime=lifetime)
        async with open_tools(URL, tokens, transport=Seen(app=served.app)) as tools:
            first = await tools.call_many(questions("error_rate", "payments"))
            await asyncio.sleep(3.1)
            second = await tools.call_many(questions("error_rate", "payments"))

    assert first == second
    assert len(set(sent)) == len(sent) == 2
    assert not any(token in caplog.text for token in sent)


async def test_tokens_the_server_does_not_trust_stop_the_run(tmp_path: Path) -> None:
    run = await recorded_run()
    stranger = RunTokenSource.throwaway(run.run_id, run.scope)
    async with serve(tmp_path, snapshot_dir=RECORDED) as served:
        transport = httpx2.ASGITransport(app=served.app)
        async with open_tools(URL, stranger, transport=transport) as tools:
            with pytest.raises(ToolAccessError):
                await tools.call_many(questions("error_rate", *SERVICES))

    assert served.store.log.entries() == []


async def test_a_server_that_goes_away_stops_the_run_at_its_next_call(tmp_path: Path) -> None:
    run = await recorded_run()

    class Mortal(httpx2.ASGITransport):
        gone = False

        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            if self.gone:
                raise httpx2.ConnectError("refused", request=request)
            return await super().handle_async_request(request)

    async with serve(tmp_path, snapshot_dir=RECORDED) as served:
        transport = Mortal(app=served.app)
        tokens = RunTokenSource(served.signer, run.run_id, run.scope)
        async with open_tools(URL, tokens, transport=transport) as tools:
            assert await tools.call_many(questions("error_rate", "payments"))
            transport.gone = True
            with pytest.raises(ToolAccessError):
                await tools.call_many(questions("error_rate", *SERVICES))


async def refused_code(tools: McpEvidenceTools, served: Served, name: str, arguments: Any) -> str:
    """Send a call the client itself would never send, with the run's own token."""
    async with served.client(tools.tokens.token()) as client:
        with pytest.raises(MCPError) as refused:
            await client.call_tool(name, arguments)
    code: str = refused.value.error.data["code"]
    return code


async def test_injected_wishes_sent_to_the_server_are_refused_and_audited(tmp_path: Path) -> None:
    run = await recorded_run()
    attacks = [
        ("run_shell", {"command": "id"}, DecisionCode.TOOL_NOT_AVAILABLE),
        (
            "error_rate",
            {"service": "payments", **WINDOW, "scope": "live"},
            DecisionCode.INVALID_ARGUMENTS,
        ),
        ("error_rate", {"service": "billing", **WINDOW}, DecisionCode.SERVICE_NOT_ALLOWED),
    ]
    async with serve(tmp_path, snapshot_dir=RECORDED) as served, tools_on(served, run) as tools:
        for name, arguments, code in attacks:
            assert await refused_code(tools, served, name, arguments) == code.value
        (answer,) = await tools.call_many(questions("error_rate", "billing"))
        entries = served.store.log.entries()

    assert isinstance(answer, ToolFailure)
    assert answer.code is ToolFailureCode.REFUSED
    assert [call.decision for call, _ in entries] == [code for *_, code in attacks] + [
        DecisionCode.SERVICE_NOT_ALLOWED
    ]
    assert {call.caller.run_id for call, _ in entries} == {run.run_id}
    assert all(done is None for _, done in entries)


async def test_many_checks_end_at_the_rate_limit_of_the_run(tmp_path: Path) -> None:
    run = await recorded_run()
    many = [tool_request("log_errors", service="payments", **WINDOW, contains=str(n)) for n in range(125)]
    async with serve(tmp_path, snapshot_dir=RECORDED) as served, tools_on(served, run, pauses_s=()) as tools:
        answered = await tools.call_many(many)
        decisions = Counter(call.decision for call, _ in served.store.log.entries())

    assert sum(isinstance(item, ToolFailure) for item in answered) == 5
    assert decisions == {DecisionCode.ALLOWED: 120, DecisionCode.RATE_LIMITED: 1}


async def test_an_unavailable_answer_or_another_run_gives_nothing_to_cite(tmp_path: Path) -> None:
    run = await recorded_run()
    ask = tool_request("get_trace", trace_id=uuid4().hex)
    async with serve(tmp_path, snapshot_dir=RECORDED) as served, tools_on(served, run) as tools:
        (missing,) = await tools.call_many([ask])
        (elsewhere,) = await tools.call_many(questions("error_rate", "payments"))
    assert isinstance(missing, Evidence)
    assert isinstance(elsewhere, Evidence)
    assert missing.status == "unavailable"
    compressed = compress([missing], run.alert, 8_000)

    for foreign in (missing.evidence_id, elsewhere.evidence_id):
        cites = diagnosis(hypotheses=[hypothesis("payments", foreign)], not_enough_evidence=None)
        assert foreign not in compressed.shown_ids
        assert citation_problems(Diagnosis.model_validate(cites), compressed)
