import asyncio
import time

import pytest

from copilot.engine.telemetry.snapshot.store import DEFAULT_MEMORY_LIMIT, ParquetStore

ENDLESS = "SELECT count(*) FROM range(100000000000) a WHERE a.range % 7 = ?"


async def test_an_abandoned_query_frees_its_thread() -> None:
    store = ParquetStore(DEFAULT_MEMORY_LIMIT)
    for _ in range(2):  # as many as there are threads
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.3):
                await store.fetch(ENDLESS, 1)
    started = time.perf_counter()
    assert await store.fetch("SELECT 1") == [(1,)]
    assert time.perf_counter() - started < 5
