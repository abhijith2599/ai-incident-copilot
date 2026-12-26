"""Attack tests 7-10, 14 and 20: what a valid token still does not allow."""

import json
from datetime import datetime
from typing import Any

import anyio
import pytest
from mcp.shared.exceptions import MCPError

from copilot.engine.mcp_server.admission import MAX_CALLS
from copilot.engine.mcp_server.contracts import Policy, Role, ToolCallRecord
from copilot.engine.mcp_server.errors import PolicyFileError
from copilot.engine.mcp_server.policy import load_policy
from copilot.engine.mcp_server.tool_call import ToolCall
from tests.unit.engine.mcp_server.access.harness import (
    DIFF,
    INCIDENT,
    LOGS,
    SHOWN_TO_EXTERNAL,
    WINDOW,
    answer,
    legacy,
    limited_policy,
    modern,
    serve,
    shipped_policy,
    token,
)


@pytest.mark.parametrize("legacy_client", [False, True])
async def test_7_external_client_sees_and_calls_only_its_tools(legacy_client: bool) -> None:
    async with serve() as bench, bench.client(token(Role.EXTERNAL), legacy=legacy_client) as client:
        assert {tool.name for tool in (await client.list_tools()).tools} == SHOWN_TO_EXTERNAL
        assert not (await client.call_tool("log_errors", LOGS)).is_error
        refusals = []
        for name, arguments in (("diff", DIFF), ("recent_deploys", WINDOW), ("no_such_tool", DIFF)):
            with pytest.raises(MCPError) as refused:
                await client.call_tool(name, arguments)
            refusals.append(refused.value.error)
        assert refusals[0] == refusals[1] == refusals[2]
        assert [call.tool.value for call, _ in bench.ran] == ["log_errors"]


@pytest.mark.parametrize("arguments", [DIFF, {}, None, [1], {"service": "nope"}, {"bad": "x"}])
async def test_7_forbidden_tool_answers_like_an_unknown_one(arguments: Any) -> None:
    async with serve() as bench:
        answers = []
        for name in ("diff", "nope"):
            params = {"name": name, "arguments": arguments}
            for body, headers in (modern("tools/call", params), (legacy("tools/call", params), None)):
                response = await bench.post(body, headers, bearer=token(Role.EXTERNAL))
                answers.append((response.status_code, answer(response)))
        assert answers[:2] == answers[2:]
        assert set(bench.audit.decisions) == {"tool_not_available"}


async def test_7_agent_sees_every_tool() -> None:
    async with serve() as bench, bench.client(token()) as client:
        assert {tool.name for tool in (await client.list_tools()).tools} == {
            *SHOWN_TO_EXTERNAL,
            "recent_deploys",
            "diff",
        }


async def test_8_role_without_policy_may_do_nothing() -> None:
    policy = Policy(roles={Role.AGENT: shipped_policy().roles[Role.AGENT]})
    async with serve(policy) as bench, bench.client(token(Role.EXTERNAL)) as client:
        assert (await client.list_tools()).tools == []
        with pytest.raises(MCPError, match="not available"):
            await client.call_tool("log_errors", LOGS)
        assert bench.ran == []


ROLE = "{tools: [diff], services: [gateway], max_window_minutes: 60, rate_limit: {calls: 1, per_seconds: 1}}"


@pytest.mark.parametrize(
    "text",
    [
        f"rolse: {{agent: {ROLE}}}",
        f"roles: {{admin: {ROLE}}}",
        f"roles: {{agent: {ROLE.replace('tools', 'tool')}}}",
        f"roles: {{agent: {ROLE.replace('diff', 'dif')}}}",
        f"roles: {{agent: {ROLE}, agent: {ROLE}}}",
        f"roles: {{agent: {ROLE.replace('services: [gateway]', 'services: []')}}}",
        "",
        "roles: [",
        "!!python/object/apply:os.getcwd []",
    ],
)
def test_8_mistake_in_the_policy_file_stops_the_server(tmp_path: Any, text: str) -> None:
    path = tmp_path / "policy.yaml"
    path.write_text(f"roles: {{agent: {ROLE}}}", encoding="utf-8")
    assert load_policy(path).roles
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PolicyFileError):
        load_policy(path)


def test_8_missing_policy_file_stops_the_server(tmp_path: Any) -> None:
    with pytest.raises(PolicyFileError):
        load_policy(tmp_path / "none.yaml")


def audited(record: ToolCallRecord) -> dict[str, Any]:
    """The recorded arguments with their times parsed, to compare with what the tool received."""
    values = dict(record.arguments or {})
    return values | {key: datetime.fromisoformat(values[key]) for key in ("start", "end")}


@pytest.mark.parametrize(
    "extra",
    [{"min_duration_ms": "5"}, {"min_duration_ms": 5.0, "errors_only": "yes"}, {"errors_only": 1}, {}],
)
async def test_9_tool_runs_on_exactly_what_was_audited(extra: dict[str, Any]) -> None:
    offset = {"start": "2026-12-25T20:00:00+01:00", "end": "2026-12-26T01:00:00+05:30"}
    async with serve() as bench:
        assert "result" in await bench.call("slow_traces", {"service": "gateway", **offset, **extra})
        [(call, received)] = bench.ran
        [record] = bench.audit.records
        assert received == audited(record)
        assert str(received["start"]) == "2026-12-25 19:00:00+00:00"  # the raw time was +01:00
        assert call.arguments.model_dump(mode="json", exclude_none=True) == record.arguments
        assert call.services == shipped_policy().roles[Role.AGENT].services


@pytest.mark.parametrize(
    "extra", [{"scope": "live"}, {"query": "{}"}, {"min_duration_ms": "5; drop"}, {"Service": "x"}]
)
async def test_9_extra_or_wrong_argument_is_refused(extra: dict[str, Any]) -> None:
    async with serve() as bench:
        refused = await bench.call("slow_traces", {**LOGS, **extra})
        assert refused["error"]["data"] == {"code": "invalid_arguments"}
        assert bench.ran == []


@pytest.mark.parametrize(
    ("role", "changes", "code"),
    [
        (Role.AGENT, {"end": "2026-12-25T21:00:01Z"}, "invalid_arguments"),
        (Role.EXTERNAL, {"end": "2026-12-25T20:00:01Z"}, "window_too_long"),
        (Role.AGENT, {"end": "2026-12-25T18:00:00Z"}, "invalid_arguments"),
        (Role.AGENT, {"start": "2026-12-25T19:00:00"}, "invalid_arguments"),
        (Role.AGENT, {"start": "0001-01-01T00:00:00+14:00"}, "invalid_arguments"),
        (Role.AGENT, {"service": "copilot-api"}, "service_not_allowed"),
        (Role.AGENT, {"service": "gateway\n"}, "invalid_arguments"),
    ],
)
async def test_10_window_and_service_are_checked(role: Role, changes: dict[str, str], code: str) -> None:
    async with serve() as bench:
        refused = await bench.call("log_errors", {**LOGS, **changes}, bearer=token(role))
        assert refused["error"]["data"] == {"code": code}
        assert bench.audit.decisions == [code]
        assert bench.ran == []


async def test_14_concurrent_callers_see_only_their_own_data() -> None:
    running, most = 0, 0

    async def body(call: ToolCall) -> str:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await anyio.sleep(0.001)
        running -= 1
        return f"data of {call.caller.scope} for {call.caller.subject}"

    # More calls at once than the server takes on, so the clients share out their turns.
    turns = anyio.Semaphore(MAX_CALLS)
    async with serve(limited_policy(1000), body=body) as bench:

        async def ask(number: int) -> None:
            scope = "live" if number % 3 == 0 else f"snapshot:{INCIDENT[:-2]}{number % 7:02x}"
            role = Role.AGENT if number % 2 else Role.EXTERNAL
            bearer = token(role, subject=f"s{number}", scope=scope)
            params = {"name": "log_errors", "arguments": LOGS}
            body, headers = (
                modern("tools/call", params) if number % 5 else (legacy("tools/call", params), None)
            )
            async with turns:
                result = answer(await bench.post(body, headers, bearer=bearer))["result"]
            assert result["content"][0]["text"] == f"data of {scope} for s{number}"

        async with anyio.create_task_group() as group:
            for number in range(300):
                group.start_soon(ask, number)
        assert len(bench.audit.results) == 300
        assert most == 4


async def test_20_flood_is_limited_and_leaves_one_row_per_window() -> None:
    now = [1000.0]
    async with serve(limited_policy(5), clock=lambda: now[0]) as bench:
        for _ in range(2):
            for _ in range(30):
                await bench.call("log_errors", LOGS)
            malformed = answer(await bench.post(legacy("tools/call", {"name": []})))
            assert malformed["error"]["data"] == {"code": "rate_limited"}
            now[0] += 60
        assert bench.audit.decisions == (["allowed"] * 5 + ["rate_limited"]) * 2
        assert len(bench.ran) == 10


async def test_20_limit_comes_before_validation_and_counts_refused_calls() -> None:
    async with serve(limited_policy(2)) as bench:
        codes = [(await bench.call("nope", {}))["error"]["data"]["code"] for _ in range(4)]
        assert codes == ["tool_not_available"] * 2 + ["rate_limited"] * 2
        assert "result" in await bench.call("log_errors", LOGS, bearer=token(subject="other"))
        assert json.dumps(LOGS) not in bench.audit.records[2].model_dump_json()
