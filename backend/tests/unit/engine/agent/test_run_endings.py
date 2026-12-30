"""However a run ends, the store hears of it, and what it was for is not lost."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from copilot.engine.agent.contracts import RunRequest, RunStatus, RunStop
from copilot.engine.agent.errors import RunNotStoredError, RunTimeoutError
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.llm_gateway.contracts import CallKey, ChatRequest, ChatResponse, Route
from tests.unit.engine.agent.parts import ROUTE, QuietTools, ScriptedChat, deps, diagnosis, run_request


class NeverAnswers(ScriptedChat):
    def __init__(self) -> None:
        super().__init__()
        self.is_asked = asyncio.Event()

    async def complete(self, key: CallKey, request: ChatRequest) -> ChatResponse:
        self.is_asked.set()
        await asyncio.Event().wait()
        raise AssertionError


class SlowStore(InMemoryRunStore):
    """Its `finish` waits, as a database does, until the test opens it."""

    def __init__(self) -> None:
        super().__init__()
        self.is_finishing = asyncio.Event()
        self.opened = asyncio.Event()

    async def finish(self, run_id: UUID, status: RunStatus, **rest: Any) -> None:
        self.is_finishing.set()
        await self.opened.wait()
        await super().finish(run_id, status, **rest)


class BrokenStore(InMemoryRunStore):
    """Refuses to finish as often as `refusals` says."""

    def __init__(self, refusals: int) -> None:
        super().__init__()
        self._refusals = refusals

    async def finish(self, run_id: UUID, status: RunStatus, **rest: Any) -> None:
        self._refusals -= 1
        if self._refusals >= 0:
            raise ConnectionError("gone")
        await super().finish(run_id, status, **rest)


async def cancelled_twice(store: SlowStore, chat: ScriptedChat, until: Callable[[], Awaitable[Any]]) -> UUID:
    """Start a run, cancel it after `until` and again while the store waits; return its id."""
    request = run_request()
    run = asyncio.create_task(run_agent(request, deps(chat, QuietTools(), store)))
    await until()
    run.cancel()
    await store.is_finishing.wait()
    run.cancel()
    await asyncio.sleep(0)
    assert not run.done()
    store.opened.set()
    with pytest.raises(asyncio.CancelledError):
        await run
    return request.run_id


async def test_a_run_that_is_interrupted_twice_is_stored_as_deferred() -> None:
    store, chat = SlowStore(), NeverAnswers()

    run_id = await cancelled_twice(store, chat, chat.is_asked.wait)

    stored = store.get(run_id)
    assert (stored.status, stored.stop) == (RunStatus.DEFERRED, RunStop(code="interrupted"))


async def test_a_run_interrupted_while_its_report_is_stored_keeps_the_report() -> None:
    store = SlowStore()

    run_id = await cancelled_twice(store, ScriptedChat(lambda _: diagnosis()), store.is_finishing.wait)

    assert store.get(run_id).status is RunStatus.NOT_ENOUGH_EVIDENCE


async def test_a_run_interrupted_while_it_is_being_stored_does_not_stay_running() -> None:
    class SlowStart(InMemoryRunStore):
        async def start(self, request: RunRequest, route: Route) -> None:
            await super().start(request, route)
            await asyncio.sleep(0.05)  # written, but the answer of the database is still on its way

    store, request = SlowStart(), run_request()
    run = asyncio.create_task(run_agent(request, deps(ScriptedChat(), QuietTools(), store)))
    await asyncio.sleep(0.01)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    assert store.get(request.run_id).stop == RunStop(code="interrupted")


async def test_a_used_run_id_leaves_the_other_run_alone() -> None:
    store, request = InMemoryRunStore(), run_request()
    await store.start(request, ROUTE)

    with pytest.raises(ValueError, match="exists"):
        await run_agent(request, deps(ScriptedChat(), QuietTools(), store))

    assert store.get(request.run_id).status is RunStatus.RUNNING


async def test_the_whole_run_has_one_time_cap() -> None:
    store, request = InMemoryRunStore(), run_request()

    async with asyncio.timeout(3):  # else a cap that is not taken from `deps` would pass as well
        with pytest.raises(RunTimeoutError):
            await run_agent(request, deps(NeverAnswers(), QuietTools(), store, max_seconds=0.2))

    stored = store.get(request.run_id)
    assert (stored.status, stored.stop) == (RunStatus.DEFERRED, RunStop(code="agent.time_used_up"))


async def test_a_timeout_of_something_else_is_not_the_cap() -> None:
    def fail(_: ChatRequest) -> str:
        raise TimeoutError

    store, request = InMemoryRunStore(), run_request()
    with pytest.raises(TimeoutError):
        await run_agent(request, deps(ScriptedChat(fail), QuietTools(), store))

    assert store.get(request.run_id).status is RunStatus.FAILED


@pytest.mark.parametrize(("refusals", "status"), [(1, RunStatus.FAILED), (2, RunStatus.RUNNING)])
async def test_a_report_that_cannot_be_stored_is_not_lost(refusals: int, status: RunStatus) -> None:
    store, request = BrokenStore(refusals), run_request()

    with capture_logs() as logs, pytest.raises(RunNotStoredError) as caught:
        await run_agent(request, deps(ScriptedChat(lambda _: diagnosis()), QuietTools(), store))

    assert caught.value.report.status is RunStatus.NOT_ENOUGH_EVIDENCE
    assert caught.value.run_id == request.run_id
    assert store.get(request.run_id).status is status
    ends = ["run_not_stored", *(["run_end_not_stored"] if status is RunStatus.RUNNING else [])]
    assert [entry["event"] for entry in logs] == ends


async def test_a_broken_store_does_not_hide_why_a_run_stopped() -> None:
    def fail(_: ChatRequest) -> str:
        raise RuntimeError("the real reason")

    with capture_logs() as logs, pytest.raises(RuntimeError, match="the real reason"):
        await run_agent(run_request(), deps(ScriptedChat(fail), QuietTools(), BrokenStore(9)))

    assert [entry["event"] for entry in logs] == ["run_end_not_stored"]
