"""Callers that send all they can must not keep the others out."""

import anyio

from copilot.engine.mcp_server.tool_call import ToolCall
from tests.unit.engine.mcp_server.access.harness import LOGS, serve, token
from tests.unit.engine.mcp_server.access.test_resilience import wait_until

GREEDY = ("a", "b", "c")


async def test_three_greedy_subjects_do_not_get_every_seat() -> None:
    release = anyio.Event()

    async def wait(_: ToolCall) -> str:
        await release.wait()
        return "data"

    answers = []
    async with serve(body=wait) as bench, anyio.create_task_group() as group:

        async def ask(subject: str) -> None:
            answers.append((subject, await bench.call("log_errors", LOGS, bearer=token(subject=subject))))

        for subject in GREEDY:
            for _ in range(8):
                group.start_soon(ask, subject)
        await wait_until(lambda: "rate_limited" in bench.audit.decisions)
        await anyio.sleep(0.2)
        group.start_soon(ask, "victim")
        await wait_until(lambda: any(row.caller.subject == "victim" for row in bench.audit.records))
        release.set()

    (answer,) = [answer for subject, answer in answers if subject == "victim"]
    assert "result" in answer
