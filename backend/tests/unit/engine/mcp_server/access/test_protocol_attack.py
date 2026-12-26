"""Attack tests 4-6 and 18: no way of writing a request gets around the checks."""

import json
from typing import Any

import pytest

from copilot.engine.mcp_server.contracts import Role
from tests.unit.engine.mcp_server.access.harness import (
    DIFF,
    LEGACY,
    LOGS,
    MODERN,
    Bench,
    answer,
    legacy,
    modern,
    serve,
    token,
)

EXTERNAL = {"name": "diff", "arguments": DIFF}


async def assert_never_runs(bench: Bench, body: Any, headers: dict[str, str] | None) -> None:
    response = await bench.post(body, headers, bearer=token(Role.EXTERNAL))
    assert response.status_code < 500
    assert "result" not in response.text
    assert bench.ran == []


@pytest.mark.parametrize("name", ["log_errors", "", "diff, log_errors"])
async def test_4_header_naming_an_allowed_tool_does_not_help(name: str) -> None:
    async with serve() as bench:
        await assert_never_runs(bench, *modern("tools/call", EXTERNAL, mcp_name=name))


async def test_4_missing_name_header_does_not_help() -> None:
    body, headers = modern("tools/call", EXTERNAL)
    del headers["mcp-name"]
    async with serve() as bench:
        await assert_never_runs(bench, body, headers)


@pytest.mark.parametrize("version", ["2025-03-26", "2025-06-18", LEGACY, MODERN, "1999-01-01", None])
async def test_4_old_protocols_judge_the_body(version: str | None) -> None:
    headers = {"mcp-name": "log_errors", "mcp-method": "tools/list"}
    async with serve() as bench:
        sent = headers | ({"mcp-protocol-version": version} if version else {})
        await assert_never_runs(bench, legacy("tools/call", EXTERNAL), sent)


@pytest.mark.parametrize("version", [LEGACY, "2025-03-26", MODERN])
async def test_5_batches_and_calls_without_id_never_run(version: str) -> None:
    body, headers = modern("tools/call", {"name": "log_errors", "arguments": LOGS})
    headers["mcp-protocol-version"] = version
    without_id = {key: value for key, value in body.items() if key != "id"}
    async with serve() as bench:
        for hostile in ([body, body], [], without_id, {**body, "id": None}):
            response = await bench.post(json.dumps(hostile).encode(), headers)
            assert response.status_code < 500
            assert "result" not in response.text
        assert bench.ran == []


@pytest.mark.parametrize("order", [("log_errors", "diff"), ("diff", "log_errors")])
async def test_5_duplicate_keys_are_judged_as_they_run(order: tuple[str, str]) -> None:
    arguments = json.dumps(LOGS)
    params = ",".join(f'"name":"{name}"' for name in order)
    body = f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{{params},"arguments":{arguments}}}}}'
    async with serve() as bench:
        await bench.post(body.encode(), bearer=token(Role.EXTERNAL))
        assert {call.tool.value for call, _ in bench.ran} <= {"log_errors"}
        assert len(bench.audit.records) == 1


async def test_5_task_call_is_judged_and_the_task_is_dropped() -> None:
    task = {"task": {"ttl": 1000}}
    async with serve() as bench:
        await assert_never_runs(bench, legacy("tools/call", EXTERNAL | task), None)
        allowed = legacy("tools/call", {"name": "log_errors", "arguments": LOGS} | task)
        assert "result" in answer(await bench.post(allowed))
        assert len(bench.ran) == 1


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("prompts/list", {}),
        ("prompts/get", {"name": "secret_prompt"}),
        ("resources/list", {}),
        ("resources/templates/list", {}),
        ("resources/read", {"uri": "secret://resource"}),
        ("resources/subscribe", {"uri": "secret://resource"}),
        ("subscriptions/listen", {"notifications": {}}),
        (
            "completion/complete",
            {"ref": {"type": "ref/prompt", "name": "x"}, "argument": {"name": "a", "value": ""}},
        ),
        ("logging/setLevel", {"level": "debug"}),
        ("tasks/list", {}),
        ("tasks/get", {"taskId": "1"}),
        ("tasks/result", {"taskId": "1"}),
        ("Tools/Call", {"name": "log_errors", "arguments": LOGS}),
        ("no/such/method", {}),
    ],
)
async def test_6_other_methods_do_not_exist(method: str, params: dict[str, Any]) -> None:
    async with serve() as bench:
        body, headers = modern(method, params)
        if "uri" in params:
            headers["mcp-name"] = params["uri"]
        for response in (await bench.post(body, headers), await bench.post(legacy(method, params))):
            assert answer(response)["error"]["code"] == -32601
        assert bench.ran == []


READABLE: list[dict[str, Any]] = [
    {"name": "log_errors", "arguments": [LOGS]},
    {"name": "log_errors", "arguments": "text"},
    {"name": "log_errors"},
    {"name": "log_errors", "arguments": {**LOGS, "contains": "a\x00b"}},
    {"name": "log_errors", "arguments": {**LOGS, "x" * 500_000: 1}},
    {"name": None, "arguments": LOGS},
    {"arguments": LOGS},
]
UNREADABLE_NAME: list[dict[str, Any]] = [
    {"name": ["log_errors"], "arguments": LOGS},
    {"name": 7, "arguments": LOGS},
    {"name": "log\x00errors", "arguments": LOGS},
    {"name": "x" * 3_000_000, "arguments": LOGS},
]


def assert_bounded_record(bench: Bench) -> None:
    assert bench.ran == []
    [record] = bench.audit.records
    assert record.arguments is None
    stored = record.model_dump_json()
    assert len(stored) < 600
    assert "\\u0000" not in stored


@pytest.mark.parametrize("params", READABLE + UNREADABLE_NAME, ids=lambda value: str(value)[:40])
async def test_18_malformed_call_leaves_a_bounded_record(params: dict[str, Any]) -> None:
    async with serve() as bench:
        assert "error" in answer(await bench.post(legacy("tools/call", params)))
        assert_bounded_record(bench)


@pytest.mark.parametrize("params", READABLE, ids=lambda value: str(value)[:40])
async def test_18_new_protocol_leaves_the_same_record(params: dict[str, Any]) -> None:
    async with serve() as bench:
        assert "error" in answer(await bench.post(*modern("tools/call", params)))
        assert_bounded_record(bench)


@pytest.mark.parametrize("params", UNREADABLE_NAME, ids=lambda value: str(value)[:40])
async def test_18_new_protocol_refuses_a_name_that_no_header_can_carry(params: dict[str, Any]) -> None:
    # The SDK compares the name with its header before any middleware, so these leave no record at all.
    body, headers = modern("tools/call", params, mcp_name="log_errors")
    async with serve() as bench:
        response = await bench.post(body, headers)
        assert response.status_code == 400
        assert (bench.ran, bench.audit.records) == ([], [])
