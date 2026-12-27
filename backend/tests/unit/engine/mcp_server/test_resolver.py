"""Snapshots are opened once, kept while they are used, and forgotten when they fail."""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.mcp_server.contracts import Caller, ProviderUnavailableError, Role
from copilot.engine.mcp_server.resolver import ScopedProviderResolver
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider


class Opener:
    """Stands in for `SnapshotProvider.open`, which runs in a worker thread."""

    def __init__(self) -> None:
        self.opened: list[str] = []
        self.gate = threading.Event()
        self.gate.set()
        self.broken: set[str] = set()

    def open(self, directory: Path, _memory_limit: str) -> object:
        self.opened.append(directory.name)
        assert self.gate.wait(5)
        if directory.name in self.broken:
            raise OSError(f"cannot read {directory}")
        return object()


@pytest.fixture
def opener(monkeypatch: pytest.MonkeyPatch) -> Opener:
    stand_in = Opener()
    monkeypatch.setattr(SnapshotProvider, "open", stand_in.open)
    return stand_in


def incident(number: int) -> str:
    return f"inc-20261201T100000Z-{number:06x}"


def caller(number: int | None = None) -> Caller:
    scope = "live" if number is None else f"snapshot:{incident(number)}"
    return Caller(subject="test", role=Role.AGENT, scope=scope, jti="1")


def resolver(capacity: int = 4, live: Any = None) -> ScopedProviderResolver:
    return ScopedProviderResolver(Path("snapshots"), "64MB", live, capacity)


async def test_callers_at_the_same_time_share_one_opening(opener: Opener) -> None:
    under_test = resolver()
    providers = await asyncio.gather(*(under_test.resolve(caller(1)) for _ in range(20)))

    assert opener.opened == [incident(1)]
    assert len(set(map(id, providers))) == 1


async def test_a_caller_that_gives_up_does_not_abort_the_opening(opener: Opener) -> None:
    under_test = resolver()
    opener.gate.clear()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await under_test.resolve(caller(1))
    opener.gate.set()

    assert await under_test.resolve(caller(1))
    assert opener.opened == [incident(1)]


async def test_the_least_recently_used_snapshot_is_dropped(opener: Opener) -> None:
    under_test = resolver(capacity=2)
    for number in (1, 2, 1, 3, 1, 2):
        await under_test.resolve(caller(number))

    assert opener.opened == [incident(number) for number in (1, 2, 3, 2)]


async def test_a_failure_is_neutral_and_not_remembered(opener: Opener) -> None:
    under_test = resolver()
    opener.broken.add(incident(1))
    with pytest.raises(ProviderUnavailableError) as caught:
        await under_test.resolve(caller(1))
    opener.broken.clear()

    assert str(caught.value) == ""
    assert caught.value.__suppress_context__
    assert await under_test.resolve(caller(1))
    assert opener.opened == [incident(1)] * 2


async def test_closing_waits_for_openings(opener: Opener) -> None:
    under_test = resolver()
    opener.gate.clear()
    waiting = asyncio.create_task(under_test.resolve(caller(1)))
    await asyncio.sleep(0)
    closing = asyncio.create_task(under_test.close())
    await asyncio.sleep(0.05)
    assert not closing.done()
    opener.gate.set()
    await closing

    assert await waiting


async def test_live_data_comes_from_the_live_provider_if_there_is_one() -> None:
    live = object()
    assert await resolver(live=live).resolve(caller()) is live
    with pytest.raises(ProviderUnavailableError):
        await resolver().resolve(caller())


async def test_an_opening_that_runs_is_never_evicted(opener: Opener) -> None:
    under_test = resolver(capacity=1)
    opener.gate.clear()
    waiting = [asyncio.create_task(under_test.resolve(caller(number))) for number in (1, 2, 1)]
    await asyncio.sleep(0.05)
    opener.gate.set()
    await asyncio.gather(*waiting)

    assert sorted(opener.opened) == [incident(1), incident(2)]


async def test_a_late_failure_leaves_the_newer_opening(opener: Opener) -> None:
    under_test = resolver()
    opener.broken.add(incident(1))
    failed = asyncio.create_task(under_test._load(incident(1)))
    await asyncio.wait({failed})
    opener.broken.clear()
    await under_test.resolve(caller(1))

    under_test._settle(incident(1), failed)
    await under_test.resolve(caller(1))

    assert opener.opened == [incident(1)] * 2
