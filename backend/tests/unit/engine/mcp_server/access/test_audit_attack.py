"""Attack tests 16, 17 and 22: nothing runs unrecorded, and a crash tells nothing."""

import json
import time
from collections.abc import Callable
from typing import Any

import anyio
import pytest

from copilot.engine.mcp_server.answers import CALL_ID_META
from copilot.engine.mcp_server.contracts import AuditError, CallOutcome, Role, evidence_id
from copilot.engine.mcp_server.tool_call import ToolCall
from tests.unit.engine.mcp_server.access.harness import (
    DIFF,
    LEGACY,
    LOGS,
    Bench,
    answer,
    legacy,
    modern,
    serve,
    token,
)

WrittenLogs = Callable[[], str]
CONFIDENTIAL = "postgresql://admin:hunter2@db/audit C:/private/keys.pem"


async def fail() -> None:
    raise AuditError(CONFIDENTIAL)


async def crash() -> None:
    raise RuntimeError(CONFIDENTIAL)


@pytest.mark.parametrize("failure", [fail, crash, anyio.sleep_forever])
async def test_16_unrecorded_call_is_refused_in_time(failure: Any, written_logs: WrittenLogs) -> None:
    async with serve() as bench:
        bench.audit.before_record = failure
        started = time.perf_counter()
        for arguments, name in ((LOGS, "log_errors"), ({}, "nope")):
            refused = await bench.call(name, arguments)
            assert refused["error"]["data"] == {"code": "temporarily_unavailable"}
            assert "hunter2" not in json.dumps(refused)
        assert time.perf_counter() - started < 5
        assert bench.ran == []
        assert "hunter2" not in written_logs()


@pytest.mark.parametrize("failure", [fail, crash, anyio.sleep_forever])
async def test_17_answer_goes_out_when_the_outcome_is_not_recorded(
    failure: Any, written_logs: WrittenLogs
) -> None:
    async with serve() as bench:
        bench.audit.before_finish = failure
        assert "result" in await bench.call("log_errors", LOGS)
        assert len(bench.audit.records) == 1
    logged = written_logs()
    assert "tool_outcome_not_recorded" in logged
    assert "hunter2" not in logged


async def disconnect_during(bench: Bench, body: Any, headers: dict[str, str], started: anyio.Event) -> None:
    """Send one request at the ASGI level and hang up once the tool runs."""
    content = json.dumps(body).encode()
    sent = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    sent |= {"host": "127.0.0.1:8100", "authorization": f"Bearer {token()}", **headers}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "root_path": "",
        "query_string": b"",
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8100),
        "headers": [(key.encode(), value.encode()) for key, value in sent.items()],
    }
    messages = [{"type": "http.request", "body": content, "more_body": False}]

    async def receive() -> dict[str, Any]:
        if messages:
            return messages.pop()
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(_: Any) -> None:
        await anyio.lowlevel.checkpoint()

    with anyio.move_on_after(5):
        await bench.app(scope, receive, send)


@pytest.mark.parametrize("new_protocol", [True, False])
async def test_17_outcome_is_recorded_when_the_client_disconnects(new_protocol: bool) -> None:
    started = anyio.Event()

    async def slow(_: ToolCall) -> str:
        started.set()
        await anyio.sleep(0.3)
        return "late"

    params = {"name": "log_errors", "arguments": LOGS}
    old = (legacy("tools/call", params), {"mcp-protocol-version": LEGACY})
    async with serve(body=slow) as bench:
        await disconnect_during(bench, *(modern("tools/call", params) if new_protocol else old), started)
        with anyio.fail_after(5):
            await bench.audit.finished.wait()
        [record] = bench.audit.records
        assert bench.audit.results[record.id].outcome is CallOutcome.ERROR  # the SDK cancels the tool


@pytest.mark.parametrize("new_protocol", [True, False])
async def test_22_crash_leaks_nothing(new_protocol: bool, written_logs: WrittenLogs) -> None:
    async def explode(_: ToolCall) -> str:
        raise RuntimeError(CONFIDENTIAL)

    bearer = token()
    params = {"name": "log_errors", "arguments": LOGS}
    async with serve(body=explode) as bench:
        body, headers = modern("tools/call", params) if new_protocol else (legacy("tools/call", params), None)
        response = await bench.post(body, headers, bearer=bearer)
        assert answer(response)["result"]["isError"] is True
        [result] = bench.audit.results.values()
        assert result.outcome is CallOutcome.ERROR
    logged = written_logs()
    everything = response.text + logged
    for secret in ("hunter2", "keys.pem", "Traceback", bearer, bearer.split(".")[2]):
        assert secret not in everything
    assert "RuntimeError in explode" in logged


async def test_order_record_then_tool_then_outcome() -> None:
    events: list[str] = []

    async def note(event: str) -> None:
        events.append(event)

    async def body(_: ToolCall) -> str:
        events.append("tool")
        return "x"

    async with serve(body=body) as bench:
        bench.audit.before_record = lambda: note("record")
        bench.audit.before_finish = lambda: note("finish")
        await bench.call("log_errors", LOGS)
        await bench.call("diff", DIFF, bearer=token(Role.EXTERNAL))
        await bench.call("log_errors", LOGS, bearer="forged")
    assert events == ["record", "tool", "finish", "record"]


async def test_answer_carries_ids_that_match_the_record() -> None:
    async def body(call: ToolCall) -> str:
        call.report.unavailable = call.report.truncated = True
        return "no data"

    async with serve(body=body) as bench:
        result = (await bench.call("log_errors", LOGS))["result"]
        [record] = bench.audit.records
        stored = bench.audit.results[record.id]
        assert record.arguments is not None
        assert stored.evidence_id == evidence_id("log_errors", record.arguments, "no data")
        assert (stored.outcome, stored.truncated, stored.chars) == (CallOutcome.UNAVAILABLE, True, 7)
        assert result["content"][1]["text"] == f"evidence_id: {stored.evidence_id}"
        assert result["_meta"][CALL_ID_META] == str(record.id)
