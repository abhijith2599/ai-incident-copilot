"""What leaves the laptop about a run, and that nothing depends on whether it arrives."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from pydantic import SecretStr

from copilot.engine.agent.contracts import RunStatus
from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.tracing import LangfuseSink, ModelCall, RunTrace, langfuse
from copilot.engine.tracing.langfuse import payload

START = datetime(2027, 1, 2, 10, tzinfo=UTC)
HOST = "https://langfuse.example/"
URL = "https://langfuse.example/api/public/otel/v1/traces"
CALL = ModelCall(
    seq=1,
    node="diagnose",
    model="gemini-flash",
    input_tokens=900,
    output_tokens=80,
    started_at=START + timedelta(seconds=5),
    ended_at=START + timedelta(seconds=9),
)
TRACE = RunTrace(
    run_id=UUID(int=7),
    incident_id=UUID(int=8),
    status=RunStatus.DIAGNOSED,
    stop_code=None,
    started_at=START,
    ended_at=START + timedelta(seconds=10),
    tools={ToolName.DIFF: 2},
    calls=(CALL,),
)


def spans(trace: RunTrace) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = payload(trace)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    return found


def values(span: dict[str, Any]) -> dict[str, str]:
    return {item["key"]: next(iter(item["value"].values())) for item in span["attributes"]}


def test_a_run_is_one_trace_with_its_evidence_and_its_calls() -> None:
    root, evidence, call = spans(TRACE)

    assert {span["traceId"] for span in (root, evidence, call)} == {TRACE.run_id.hex}
    assert "parentSpanId" not in root
    assert evidence["parentSpanId"] == call["parentSpanId"] == root["spanId"]
    assert len({span["spanId"] for span in (root, evidence, call)}) == 3
    assert values(evidence)["langfuse.observation.metadata.tool.diff"] == "2"
    assert evidence["endTimeUnixNano"] == call["startTimeUnixNano"]
    assert int(call["endTimeUnixNano"]) - int(call["startTimeUnixNano"]) == 4_000_000_000
    assert values(call)["gen_ai.usage.input_tokens"] == "900"
    assert root["status"]["code"] == 1


def test_a_run_without_a_report_is_an_error_with_its_code() -> None:
    failed = TRACE.model_copy(update={"status": RunStatus.DEFERRED, "stop_code": "day_limit", "calls": ()})

    root, evidence = spans(failed)

    assert root["status"]["code"] == 2
    assert values(root)["langfuse.observation.metadata.stop_code"] == "day_limit"
    assert evidence["endTimeUnixNano"] == root["endTimeUnixNano"]


def test_only_these_names_are_ever_sent() -> None:
    """A new one is a decision about privacy, so it has to be written here too."""
    metadata = "langfuse.observation.metadata."
    assert {key for span in spans(TRACE) for key in values(span)} == {
        "langfuse.trace.name",
        "session.id",
        f"{metadata}status",
        f"{metadata}tool.diff",
        "langfuse.observation.type",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
    }


async def send() -> bool:
    async with httpx.AsyncClient() as client:
        return await LangfuseSink(client, HOST, SecretStr("public"), SecretStr("hidden-key")).send(TRACE)


@respx.mock
async def test_the_key_is_in_the_header_alone() -> None:
    route = respx.post(URL).respond(200, json={})

    assert await send()

    request = route.calls.last.request
    assert request.headers["authorization"].startswith("Basic ")
    assert b"hidden-key" not in request.content
    assert json.loads(request.content) == payload(TRACE)


@respx.mock
async def test_the_key_follows_no_redirect() -> None:
    respx.post(URL).respond(307, headers={"Location": "https://elsewhere.example/"})
    other = respx.route(host="elsewhere.example").respond(200)

    assert not await send()

    assert not other.called


@respx.mock
async def test_a_server_that_never_ends_its_answer_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(langfuse, "SEND_SECONDS", 0.05)
    respx.post(URL).mock(side_effect=hang)

    async with asyncio.timeout(5):
        assert not await send()


@respx.mock
@pytest.mark.parametrize("answer", [httpx.Response(401), httpx.Response(302), httpx.ReadTimeout("slow")])
async def test_an_answer_that_is_no_yes_changes_nothing(
    answer: httpx.Response | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    respx.post(URL).mock(side_effect=[answer])

    assert not await send()

    assert "hidden-key" not in "".join(capsys.readouterr())
