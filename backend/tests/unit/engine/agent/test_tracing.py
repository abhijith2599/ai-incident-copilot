"""LangSmith's variables, which are often set on a developer's machine, must not send a run anywhere."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import TypedDict

import pytest
from langchain_core.tracers.langchain import wait_for_all_tracers
from langgraph.graph import START, StateGraph
from langsmith import run_trees, utils

from copilot.engine.agent.run import run_agent
from copilot.engine.agent.store import InMemoryRunStore
from tests.unit.engine.agent.parts import QuietTools, ScriptedChat, deps, diagnosis, run_request


class Count(TypedDict):
    count: int


SWITCHES = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING_V2")


@pytest.fixture
async def connections() -> AsyncIterator[tuple[int, list[str]]]:
    """A local server that notes every connection."""
    seen: list[str] = []

    async def note(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append("connected")
        writer.close()

    server = await asyncio.start_server(note, "127.0.0.1", 0)
    async with server:
        yield server.sockets[0].getsockname()[1], seen


@pytest.fixture
def tracing_everywhere(
    connections: tuple[int, list[str]], monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """All switches on, pointing to the local server."""
    for prefix in ("LANGSMITH", "LANGCHAIN"):
        monkeypatch.setenv(f"{prefix}_ENDPOINT", f"http://127.0.0.1:{connections[0]}")
        monkeypatch.setenv(f"{prefix}_API_KEY", "not-a-real-key")
        monkeypatch.setenv(f"{prefix}_PROJECT", "leak")
    for name in SWITCHES:
        monkeypatch.setenv(name, "true")
    monkeypatch.setattr(run_trees, "_CLIENT", None)
    _forget_cached_variables()
    yield connections[1]
    monkeypatch.undo()
    _forget_cached_variables()


def _forget_cached_variables() -> None:
    utils.get_env_var.cache_clear()  # type: ignore[attr-defined]  # its overloads hide the lru_cache


async def _flush() -> None:
    await asyncio.to_thread(wait_for_all_tracers)


async def test_a_run_connects_to_nobody_with_all_variables_set(tracing_everywhere: list[str]) -> None:
    await run_agent(
        run_request(), deps(ScriptedChat(lambda _: diagnosis()), QuietTools(), InMemoryRunStore())
    )
    await _flush()

    assert tracing_everywhere == []


async def test_the_same_variables_do_trace_an_unprotected_graph(tracing_everywhere: list[str]) -> None:
    # Shows that the test above would notice a leak.
    graph = StateGraph(Count)
    graph.add_node("nothing", lambda state: state)
    graph.add_edge(START, "nothing")
    await graph.compile().ainvoke({"count": 0})
    await _flush()

    assert tracing_everywhere
